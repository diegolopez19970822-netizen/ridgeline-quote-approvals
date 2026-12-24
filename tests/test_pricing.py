import json
import unittest
from datetime import date, timedelta
from decimal import Decimal

from ridgeline.clock import Clock
from ridgeline.config import PROJECT_ROOT, Settings
from ridgeline.flags import EXPIRED_CONTRACT, STALE_EXPORT
from ridgeline.pricing import PricingError, price_quote
from ridgeline.reporting_db import ReportingDb

NOW = "2026-10-12T09:30:00-05:00"
DB = ReportingDb.load(PROJECT_ROOT / "reporting_db")
DRAFTS = {
    d["draft_id"]: d
    for d in json.loads((PROJECT_ROOT / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]
}


def price(draft, now=NOW):
    return price_quote(draft, DB, Clock(now), timedelta(hours=36))


def draft_with(**changes):
    return {**DRAFTS["DQ-24107"], **changes}


class PricingTest(unittest.TestCase):
    def test_sample_net_totals(self):
        expected = {
            "DQ-24101": "435.23", "DQ-24102": "132.46", "DQ-24103": "728.80", "DQ-24104": "2191.00",
            "DQ-24105": "471.20", "DQ-24106": "47652.00", "DQ-24107": "456.54", "DQ-24108": "1517.40",
            "DQ-24109": "1409.86", "DQ-24110": "132.46",
        }
        self.assertEqual({k: str(price(d).net_total) for k, d in DRAFTS.items()}, expected)

    def test_dq_24107(self):
        quote = price(DRAFTS["DQ-24107"])
        self.assertEqual([line.unit_price for line in quote.lines],
                         [Decimal("8.40"), Decimal("12.04"), Decimal("39.10"), Decimal("56.55")])
        self.assertEqual(quote.list_total, Decimal("539.50"))
        self.assertEqual(quote.exact_net_total, Decimal("456.544"))
        self.assertGreater(quote.effective_discount, Decimal("0.15"))
        self.assertEqual([(f.code, f.line) for f in quote.flags], [(EXPIRED_CONTRACT, 1)])

    def test_contract_is_valid_through_its_last_day_in_central_time(self):
        # Both times are already January 1 in UTC; only the second is January 1 in Central time.
        chain = lambda now: price(DRAFTS["DQ-24107"], now).lines[2].price_source
        self.assertEqual(chain("2027-01-01T05:59:00+00:00"), "contract")
        self.assertEqual(chain("2027-01-01T06:00:00+00:00"), "list")

    def test_contract_that_has_not_started_is_ignored_without_a_flag(self):
        quote = price(DRAFTS["DQ-24107"], "2025-06-01T09:00:00-05:00")
        self.assertEqual(quote.lines[2].price_source, "list")
        self.assertNotIn(EXPIRED_CONTRACT, [f.code for f in quote.flags])

    def test_export_is_stale_only_after_36_hours(self):
        codes = lambda now: [f.code for f in price(DRAFTS["DQ-24101"], now).flags]
        self.assertEqual(codes("2026-10-12T14:00:00-05:00"), [])
        self.assertEqual(codes("2026-10-12T14:00:01-05:00"), [STALE_EXPORT])

    def test_drafts_that_cannot_be_priced(self):
        line = DRAFTS["DQ-24107"]["lines"][0]
        for draft in (
            draft_with(customer_id="C9999"),
            draft_with(lines=[]),
            draft_with(proposed_discount_pct=101),
            draft_with(lines=[{**line, "part_number": "RL000000"}]),
            draft_with(lines=[{**line, "quantity": 0}]),
            draft_with(lines=[{**line, "quantity": 1.5}]),
        ):
            with self.subTest(draft=draft), self.assertRaises(PricingError):
                price(draft)


class ClockTest(unittest.TestCase):
    def test_fixed_time_from_environment(self):
        settings = Settings.from_env({"RIDGELINE_NOW": NOW})
        self.assertEqual(Clock(settings.now, settings.timezone).today(), date(2026, 10, 12))

    def test_time_without_offset_is_rejected(self):
        with self.assertRaises(ValueError):
            Clock("2026-10-12T09:30:00")


if __name__ == "__main__":
    unittest.main()

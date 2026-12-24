import json
import logging
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from ridgeline.approvers import ApproverDataError, available_approver, check_approvers
from ridgeline.clock import Clock, parse_timestamp
from ridgeline.config import PROJECT_ROOT, Settings
from ridgeline.records import Status, Tier
from ridgeline.reporting_db import Product, ReportingDb
from ridgeline.routing import route_drafts
from ridgeline.rules import Rules, RulesError
from ridgeline.stock_client import StockResult, StockStatus
from ridgeline.store import QuoteStore

NOW = "2026-10-12T09:30:00-05:00"
CLOCK = Clock(NOW)
TODAY = date(2026, 10, 12)
RULES = Rules.load(Settings().rules_file)
SAMPLE_DB = ReportingDb.load(PROJECT_ROOT / "reporting_db")
# A part without a contract, so the effective discount equals the proposed discount.
DB = replace(SAMPLE_DB, products={"P": Product("P", "Test part", "EA", Decimal("1.00")),
                                  "Q": Product("Q", "Other part", "EA", Decimal("1.00"))})
WEST, CENTRAL = "C1002", "C1004"
FIXTURE = json.loads((PROJECT_ROOT / "stock_fixture.json").read_text(encoding="utf-8"))


class FakeStock:
    """Answers from the fixture; test parts P and Q always have plenty."""

    def get_stock(self, parts):
        results = {}
        for part in parts:
            item = FIXTURE.get(part)
            if part in ("P", "Q"):
                item = {"warehouses": {"DAL": 10**9}, "as_of": NOW}
            results[part] = (
                StockResult(part, StockStatus.FOUND, item["warehouses"], parse_timestamp(item["as_of"]))
                if item else StockResult(part, StockStatus.NOT_FOUND)
            )
        return results


def draft(discount=0, quantity=100, customer=WEST, draft_id="D1", rfq="R1", at=NOW, lines=None):
    return {
        "draft_id": draft_id, "rfq_id": rfq, "customer_id": customer, "created_at": at,
        "prepared_by": "S01",
        "proposed_discount_pct": discount,
        "lines": lines or [line("P", quantity)],
    }


def line(part, quantity, number=1, unit="EA", confidence=0.97):
    return {"line": number, "part_number": part, "quantity": quantity, "unit": unit,
            "extraction_confidence": confidence}


def route(*drafts, db=DB, rules=RULES):
    with QuoteStore(":memory:") as store:
        return route_drafts(list(drafts), db, FakeStock(), rules, CLOCK, store)


def out_of_office(*approver_ids):
    away = {i: replace(DB.approvers[i], out_from=TODAY, out_to=TODAY) for i in approver_ids}
    return replace(DB, approvers={**DB.approvers, **away})


class TierTest(unittest.TestCase):
    def check(self, item, tier, approver_id):
        [result] = route(item)
        self.assertEqual((result.tier, result.approver_id), (tier, approver_id))

    def test_specialist_only(self):
        self.check(draft(discount=5), Tier.SPECIALIST, None)

    def test_exactly_15_percent_is_specialist_only(self):
        self.check(draft(discount=15), Tier.SPECIALIST, None)

    def test_just_over_15_percent_is_not_rounded_down(self):
        self.check(draft(discount="15.0001"), Tier.REGIONAL_MANAGER, "U01")

    def test_regional_manager(self):
        self.check(draft(discount=20), Tier.REGIONAL_MANAGER, "U01")

    def test_exactly_25_percent_is_regional_manager(self):
        self.check(draft(discount=25), Tier.REGIONAL_MANAGER, "U01")

    def test_just_over_25_percent_is_vp(self):
        self.check(draft(discount="25.0001"), Tier.VP_SALES, "U05")

    def test_vp(self):
        self.check(draft(discount=30), Tier.VP_SALES, "U05")

    def test_exactly_25000_dollars_is_regional_manager(self):
        self.check(draft(quantity=25_000), Tier.REGIONAL_MANAGER, "U01")

    def test_one_cent_under_25000_dollars_is_specialist_only(self):
        item = draft(lines=[line("P", 1)])
        db = replace(DB, products={"P": Product("P", "Test part", "EA", Decimal("24999.99"))})
        [result] = route(item, db=db)
        self.assertEqual((result.tier, result.approver_id), (Tier.SPECIALIST, None))

    def test_large_total_and_large_discount_goes_to_vp_only(self):
        self.check(draft(discount=30, quantity=100_000), Tier.VP_SALES, "U05")

    def test_thresholds_come_from_the_config(self):
        [result] = route(draft(discount=12), rules=replace(RULES, specialist_max_discount_pct=Decimal(10)))
        self.assertEqual(result.tier, Tier.REGIONAL_MANAGER)


class BackupTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_backup_when_manager_is_out(self):
        [result] = route(draft(discount=20, customer=CENTRAL))
        self.assertEqual((result.approver_id, result.covering_for), ("U04", "U02"))

    def test_out_of_office_dates_are_inclusive(self):
        approver = lambda day: available_approver("U02", DB, date(2026, 10, day))
        self.assertEqual([approver(d) for d in (11, 12, 16, 17)], ["U02", "U04", "U04", "U02"])

    def test_chain_continues_when_the_backup_is_out(self):
        [result] = route(draft(discount=20), db=out_of_office("U01", "U04"))
        self.assertEqual((result.approver_id, result.covering_for), ("U05", "U01"))

    def test_quote_is_held_when_nobody_is_available(self):
        [result] = route(draft(discount=30), db=out_of_office("U05"))
        self.assertEqual((result.status, result.approver_id), (Status.NO_APPROVER, None))

    def test_circular_backups_do_not_loop(self):
        db = out_of_office("U01", "U04")
        db.approvers["U04"] = replace(db.approvers["U04"], backup_approver_id="U01")
        self.assertIsNone(available_approver("U01", db, TODAY))


class DuplicateTest(unittest.TestCase):
    FIRST = "2026-10-11T09:00:00-05:00"

    def second(self, **changes):
        first = draft(discount=18, at=self.FIRST)
        values = {"discount": 18, "draft_id": "D2", "at": "2026-10-11T10:00:00-05:00", **changes}
        return route(draft(**values), first)[1]  # passed out of order on purpose

    def test_duplicate_is_linked_and_gets_no_approver(self):
        result = self.second()
        self.assertEqual(result.status, Status.DUPLICATE)
        self.assertEqual(result.duplicate_of, "D1")
        self.assertIsNone(result.approver_id)

    def test_changed_discount_is_still_a_duplicate_and_is_recorded(self):
        result = self.second(discount=30)
        self.assertEqual(result.status, Status.DUPLICATE)
        self.assertIn("discount was 18%, now 30%", result.reason)

    def test_window(self):
        self.assertEqual(self.second(at="2026-10-12T09:00:00-05:00").status, Status.DUPLICATE)
        self.assertEqual(self.second(at="2026-10-12T09:00:01-05:00").status, Status.READY_FOR_REVIEW)

    def test_different_quantity_part_or_rfq_is_a_new_quote(self):
        for change in ({"quantity": 101}, {"lines": [line("Q", 100)]}, {"rfq": "R2"}):
            with self.subTest(change):
                self.assertEqual(self.second(**change).status, Status.READY_FOR_REVIEW)

    def test_line_order_and_confidence_do_not_matter(self):
        first = draft(at=self.FIRST, lines=[line("P", 1), line("Q", 2, number=2)])
        again = draft(draft_id="D2", lines=[line("Q", 2, confidence=0.9), line("P", 1, number=2)], at=self.FIRST)
        self.assertEqual(route(first, again)[1].status, Status.DUPLICATE)


class RulesFileTest(unittest.TestCase):
    def test_missing_value_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rules.toml"
            path.write_text("[thresholds]\n[time_limits]\n[sign_off]\n", encoding="utf-8")
            with self.assertRaisesRegex(RulesError, "specialist_max_discount_pct"):
                Rules.load(path)


class ApproverFileTest(unittest.TestCase):
    def check(self, message, **people):
        with self.assertRaisesRegex(ApproverDataError, message):
            check_approvers(replace(DB, approvers={**DB.approvers, **people}))

    def test_sample_file_is_accepted(self):
        check_approvers(DB)

    def test_unknown_backup_is_rejected(self):
        self.check("U98", U01=replace(DB.approvers["U01"], backup_approver_id="U98"))

    def test_unclear_assignments_are_rejected(self):
        self.check("West", U09=replace(DB.approvers["U01"], approver_id="U09"))
        self.check("exactly one vp_sales, found 2", U09=replace(DB.approvers["U05"], approver_id="U09"))


class SampleDraftsTest(unittest.TestCase):
    def test_all_ten(self):
        drafts = json.loads((PROJECT_ROOT / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]
        actual = {
            r.draft_id: (r.status.value, r.approver_id,
                               [(f.line, f.code) for f in r.specialist_review_flags],
                               [w.line for w in r.warnings])
            for r in route(*drafts, db=SAMPLE_DB)
        }
        self.assertEqual(actual, {
            "DQ-24101": ("ready_for_review", None, [], [1]),
            "DQ-24102": ("ready_for_review", "U01", [], []),
            "DQ-24103": ("needs_specialist", "U05", [(3, "not_in_stock_api")], []),
            "DQ-24104": ("needs_specialist", "U05", [(1, "stale_stock")], []),
            "DQ-24105": ("needs_specialist", None, [(3, "low_confidence")], [1]),
            "DQ-24106": ("ready_for_review", "U04", [], [1, 2, 3]),
            "DQ-24107": ("needs_specialist", "U01", [(1, "expired_contract")], []),
            "DQ-24108": ("needs_specialist", None, [(1, "out_of_stock")], []),
            "DQ-24109": ("needs_specialist", "U04", [(3, "low_confidence"), (6, "stale_stock")], []),
            "DQ-24110": ("duplicate", None, [], []),
        })


if __name__ == "__main__":
    unittest.main()

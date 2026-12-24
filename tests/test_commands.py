import contextlib
import io
import json
import logging
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ridgeline import config, show_failures, write_results
from ridgeline.config import PROJECT_ROOT, Settings
from ridgeline.stock_client import StockResult, StockStatus
from tests.test_routing import FakeStock

EXPIRED = "contract price 6.89 expired on 2025-12-31; list price used"
STALE = "stock reading is stale (taken 2026-10-10T08:00:00-05:00)"
# draft_id, status, net_total, effective_discount_pct, approver_id, flags, duplicate_of
EXPECTED = [
    ("DQ-24101", "specialist_only", "435.23", "8.00", None, [], None),
    ("DQ-24102", "approver_required", "132.46", "18.00", "U01", [], None),
    ("DQ-24103", "approver_required", "728.80", "26.22", "U05", [(3, "part not found in the stock API")], None),
    ("DQ-24104", "approver_required", "2191.00", "30.00", "U05", [(1, STALE)], None),
    ("DQ-24105", "specialist_only", "471.20", "5.00", None, [(3, "extraction confidence is 0.62")], None),
    ("DQ-24106", "approver_required", "47652.00", "5.00", "U04", [], None),
    ("DQ-24107", "approver_required", "456.54", "15.38", "U01", [(1, EXPIRED)], None),
    ("DQ-24108", "specialist_only", "1517.40", "10.00", None, [(1, "out of stock in all warehouses")], None),
    ("DQ-24109", "approver_required", "1409.86", "18.36", "U04",
     [(3, "extraction confidence is 0.79"), (6, STALE)], None),
    ("DQ-24110", "duplicate", "132.46", "18.00", None, [], "DQ-24102"),
]


def expected_rows():
    keys = ("draft_id", "status", "net_total", "effective_discount_pct", "approver_id",
            "specialist_review_flags", "duplicate_of")
    rows = [dict(zip(keys, row)) for row in EXPECTED]
    for row in rows:
        row["specialist_review_flags"] = [{"line": n, "reason": r} for n, r in row["specialist_review_flags"]]
    return rows


class WriteResultsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / "outputs" / "routing_results.json"

    def run_with(self, stock):
        with mock.patch.object(write_results, "RESULTS_FILE", self.file), \
                mock.patch.object(write_results, "StockClient", lambda settings: stock), \
                contextlib.redirect_stdout(io.StringIO()):
            write_results.main()

    def test_all_ten_results(self):
        self.run_with(FakeStock())
        # parse_float=str keeps the text, so this also checks that both decimals are written.
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8"), parse_float=str), expected_rows())

    def test_nothing_is_written_when_the_stock_api_is_down(self):
        class Down:
            def get_stock(self, parts):
                return {part: StockResult(part, StockStatus.UNAVAILABLE) for part in parts}

        with self.assertRaises(SystemExit):
            self.run_with(Down())
        self.assertFalse(self.file.exists())

    def test_committed_file_is_current(self):
        text = write_results.RESULTS_FILE.read_text(encoding="utf-8")
        self.assertEqual(json.loads(text, parse_float=str), expected_rows())


class ShowFailuresTest(unittest.TestCase):
    def test_output_and_no_changes_to_results(self):
        self.addCleanup(logging.basicConfig, force=True)
        before = write_results.RESULTS_FILE.read_bytes()
        output, waits = io.StringIO(), []
        with contextlib.redirect_stdout(output):
            show_failures.main(sleep=waits.append)
        text = output.getvalue()
        down, old = text.split("\n2. ")
        for attempt in (1, 2, 3):
            self.assertRegex(down, rf"attempt {attempt} of 4 failed: HTTP 503; retrying in")
        self.assertIn("attempt 4 of 4 failed: HTTP 503; giving up", down)
        self.assertEqual(len(waits), 3)
        self.assertEqual(down.count("stock unavailable after retries"), 3)
        self.assertNotIn("export is stale", down)
        self.assertIn("quote: reporting database export is stale", old)
        self.assertNotIn("stock unavailable", old)
        self.assertEqual(write_results.RESULTS_FILE.read_bytes(), before)


class EnvExampleTest(unittest.TestCase):
    def test_lists_every_setting_with_no_values(self):
        lines = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8").split()
        documented = re.findall(r"^([A-Z_]+) {2,}", config.__doc__, re.MULTILINE)
        self.assertEqual(lines, [f"{name}=" for name in documented])
        self.assertEqual(Settings.from_env({name: "" for name in documented}), Settings())


if __name__ == "__main__":
    unittest.main()

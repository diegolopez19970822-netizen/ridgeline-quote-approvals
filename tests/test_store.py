import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
import sqlite3

from ridgeline.clock import Clock
from ridgeline.records import Status
from ridgeline.routing import route_drafts
from ridgeline.store import DraftConflictError, QuoteStore
from tests.test_routing import DB, NOW, RULES, FakeStock, draft

FIRST = "2026-10-11T09:00:00-05:00"
SECOND = "2026-10-11T10:00:00-05:00"


class CountingStock(FakeStock):
    def __init__(self):
        self.parts = []

    def get_stock(self, parts):
        parts = list(parts)
        self.parts += parts
        return super().get_stock(parts)


class SeparateRunsTest(unittest.TestCase):
    """Each run opens the file again, like starting the program again."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "new_folder" / "quotes.db"

    def run_once(self, *drafts, now=NOW, stock=None):
        with QuoteStore(self.path) as store:
            return route_drafts(list(drafts), DB, stock or FakeStock(), RULES, Clock(now), store)

    def test_duplicate_from_an_earlier_run(self):
        self.run_once(draft(discount=18, at=FIRST))
        [result] = self.run_once(draft(discount=30, draft_id="D2", at=SECOND))
        self.assertEqual((result.status, result.duplicate_of, result.approver_id), (Status.DUPLICATE, "D1", None))
        self.assertIn("discount was 18%, now 30%", result.reason)

    def test_outside_the_window_is_a_new_quote(self):
        self.run_once(draft(at=FIRST))
        [result] = self.run_once(draft(draft_id="D2", at="2026-10-12T09:00:01-05:00"))
        self.assertEqual(result.status, Status.READY_FOR_REVIEW)

    def test_time_offsets_are_compared_correctly(self):
        self.run_once(draft(at=FIRST))
        [result] = self.run_once(draft(draft_id="D2", at="2026-10-12T14:00:00+00:00"))  # exactly 24 hours
        self.assertEqual(result.status, Status.DUPLICATE)

    def test_older_copy_that_arrives_late_is_a_duplicate(self):
        self.run_once(draft(draft_id="D2", at=SECOND))
        [result] = self.run_once(draft(at=FIRST))
        self.assertEqual((result.status, result.duplicate_of), (Status.DUPLICATE, "D2"))

    def test_duplicate_of_a_duplicate_links_to_the_first_quote(self):
        self.run_once(draft(at=FIRST))
        self.run_once(draft(draft_id="D2", at="2026-10-12T05:00:00-05:00"))
        [result] = self.run_once(draft(draft_id="D3", at="2026-10-13T01:00:00-05:00"))
        self.assertEqual(result.duplicate_of, "D1")

    def test_same_draft_again_keeps_its_saved_result(self):
        item = draft(discount="20.5", quantity=33, customer="C1004")
        [first] = self.run_once(item)
        stock = CountingStock()
        [again] = self.run_once({**item, "note": "sent again"}, now="2026-12-24T09:00:00-06:00", stock=stock)
        self.assertEqual(again, first)  # includes exact Decimals, approver and flags
        self.assertTrue(again.already_saved)
        self.assertEqual(stock.parts, [])

    def test_same_draft_id_with_different_content_is_rejected(self):
        self.run_once(draft())
        with self.assertRaises(DraftConflictError):
            self.run_once(draft(discount=5))

    def test_flags_survive_saving(self):
        item = draft(lines=[{**draft()["lines"][0], "extraction_confidence": 0.5}])
        [first] = self.run_once(item)
        [again] = self.run_once(item)
        self.assertEqual([f.code for f in again.specialist_review_flags], ["low_confidence"])
        self.assertEqual(again, first)

    def test_failed_draft_is_not_saved(self):
        with self.assertRaises(ValueError):
            self.run_once(draft(discount=101))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM quotes").fetchone(), (0,))

    def test_simultaneous_runs_save_only_one_original(self):
        QuoteStore(self.path).__exit__()
        start = threading.Barrier(6)
        results = []

        def worker(number):
            start.wait()
            results.extend(self.run_once(draft(draft_id=f"D{number}")))

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 6)
        self.assertEqual(sum(r.status is not Status.DUPLICATE for r in results), 1)


if __name__ == "__main__":
    unittest.main()

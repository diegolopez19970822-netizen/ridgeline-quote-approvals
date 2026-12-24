"""Approval workflow, tested through the HTTP API with a real SQLite file."""
import json
import logging
import shutil
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from ridgeline.api import create_app
from ridgeline.clock import Clock
from ridgeline.config import PROJECT_ROOT, Settings
from ridgeline.reporting_db import ReportingDb
from ridgeline.routing import route_drafts
from ridgeline.rules import Rules
from ridgeline.stock_client import StockResult, StockStatus
from ridgeline.store import QuoteStore
from tests.test_routing import NOW, FakeStock, line

DRAFTS = json.loads((PROJECT_ROOT / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]
# People: S01-S03 specialists, U01 West manager, U02 Central manager (out Oct 12-16), U04 backup, U05 VP.
EXPIRED = {"line-1-expired_contract": "Customer accepts list price"}


class StockDown:
    def get_stock(self, parts):
        return {part: StockResult(part, StockStatus.UNAVAILABLE) for part in parts}


class MovableClock(Clock):
    def set(self, now):
        self.__init__(now)


class ApiTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        shutil.copytree(PROJECT_ROOT / "reporting_db", self.folder / "reporting_db")
        self.settings = Settings(reporting_db=self.folder / "reporting_db", quote_db=self.folder / "quotes.db")
        self.clock = MovableClock(NOW)
        self.start()

    def start(self, settings=None):
        self.client = TestClient(create_app(settings or self.settings, self.clock))

    def load(self, *drafts, stock=None):
        rules = Rules.load(self.settings.rules_file)
        with QuoteStore(self.settings.quote_db) as store:
            return route_drafts(list(drafts or DRAFTS), ReportingDb.load(self.settings.reporting_db),
                                stock or FakeStock(), rules, self.clock, store)

    def edit_export(self, file, old, new):
        path = self.settings.reporting_db / file
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def get(self, path, user="S02", expect=200):
        response = self.client.get(path, headers={"X-User-Id": user} if user else {})
        self.assertEqual(response.status_code, expect, response.text)
        return response.json()

    def post(self, draft_id, action, user, expect, **body):
        response = self.client.post(f"/quotes/{draft_id}/{action}", json=body,
                                    headers={"X-User-Id": user} if user else {})
        self.assertEqual(response.status_code, expect, response.text)
        return response.json()

    def approve(self, draft_id, user, expect=200, **body):
        return self.post(draft_id, "approve", user, expect, **body)

    def reject(self, draft_id, user, expect=200, reason="Discount is too high"):
        return self.post(draft_id, "reject", user, expect, reason=reason)

    def status(self, draft_id):
        return self.get(f"/quotes/{draft_id}")["status"]

    def audit(self, draft_id):
        return self.get(f"/quotes/{draft_id}/audit")["entries"]

    def sql(self, statement, *values):
        with closing(sqlite3.connect(self.settings.quote_db)) as db, db:
            return db.execute(statement, values).fetchall()


class ListAndViewTest(ApiTest):
    def test_list_and_filter(self):
        self.load()
        self.assertEqual(len(self.get("/quotes")["quotes"]), 10)
        ready = self.get("/quotes?status=ready_for_review")["quotes"]
        self.assertEqual([q["draft_id"] for q in ready], ["DQ-24101", "DQ-24102", "DQ-24106"])

    def test_view(self):
        self.load()
        quote = self.get("/quotes/DQ-24107")
        self.assertEqual((quote["net_total"], quote["effective_discount_pct"], quote["approver_id"]),
                         ("456.54", "15.3765", "U01"))
        self.assertEqual([item["unit_price"] for item in quote["lines"]], ["8.40", "12.04", "39.10", "56.55"])
        self.assertEqual([f["id"] for f in quote["specialist_review_flags"]], list(EXPIRED))
        self.assertIsNone(self.get("/quotes/DQ-24101")["approver_id"])

    def test_missing_quote(self):
        self.get("/quotes/NOPE", expect=404)
        self.approve("NOPE", "S02", expect=404)


class ApprovalOrderTest(ApiTest):
    def test_manager_quote_takes_three_steps(self):
        self.load()
        quote = self.approve("DQ-24102", "S01")
        self.assertEqual((quote["status"], quote["approver_id"], quote["locked"]), ("pending_approval", "U01", False))
        quote = self.approve("DQ-24102", "U01")
        self.assertEqual((quote["status"], quote["approver_id"], quote["locked"]), ("pending_sign_off", "U01", True))
        quote = self.approve("DQ-24102", "S01")  # the same specialist may sign off
        self.assertEqual((quote["status"], quote["approver_id"], quote["locked"]), ("approved", "U01", True))

    def test_specialist_only_quote_is_one_action(self):
        self.load()
        quote = self.approve("DQ-24101", "S02")
        self.assertEqual((quote["status"], quote["approver_id"], quote["locked"]), ("approved", None, True))
        self.assertEqual(self.audit("DQ-24101")[-1]["action"], "reviewed_and_signed_off")

    def test_final_sign_off_can_be_turned_off(self):
        self.load()
        rules = self.folder / "rules.toml"
        text = self.settings.rules_file.read_text(encoding="utf-8")
        rules.write_text(text.replace("final_specialist_sign_off = true", "final_specialist_sign_off = false"),
                         encoding="utf-8")
        self.start(Settings(reporting_db=self.settings.reporting_db, quote_db=self.settings.quote_db,
                            rules_file=rules))
        self.approve("DQ-24102", "S01")
        self.assertEqual(self.approve("DQ-24102", "U01")["status"], "approved")

    def test_approver_who_goes_away_is_replaced_by_the_backup(self):
        self.load()
        self.approve("DQ-24102", "S01")
        self.edit_export("approvers.csv", "West,U04,,", "West,U04,2026-10-12,2026-10-13")
        self.assertEqual(self.get("/quotes/DQ-24102")["approver_id"], "U04")
        self.approve("DQ-24102", "U01", expect=403)
        quote = self.approve("DQ-24102", "U04")
        self.assertEqual((quote["approver_id"], quote["covering_for"]), ("U04", "U01"))
        rerouted = self.audit("DQ-24102")[-2]
        self.assertEqual((rerouted["actor"], rerouted["action"], rerouted["details"]),
                         ("system", "rerouted", {"approver_before": "U01", "approver_after": "U04"}))

    def test_held_quote_continues_when_an_approver_is_back(self):
        self.edit_export("approvers.csv", "vp_sales,ALL,,,", "vp_sales,ALL,,2026-10-12,2026-10-12")
        self.load()
        self.assertEqual(self.status("DQ-24104"), "no_approver_available")
        notes = {"line-1-stale_stock": "Counted by the warehouse"}
        self.approve("DQ-24104", "S01", expect=409, flag_notes=notes)
        self.clock.set("2026-10-13T09:00:00-05:00")
        quote = self.approve("DQ-24104", "S01", flag_notes=notes)
        self.assertEqual((quote["status"], quote["approver_id"]), ("pending_approval", "U05"))


class RefusalTest(ApiTest):
    def setUp(self):
        super().setUp()
        self.load()

    def assert_unchanged(self, draft_id, entries=1):
        self.assertEqual(len(self.audit(draft_id)), entries)

    def test_unknown_or_missing_user(self):
        for user in (None, "", "U99", "s02"):
            with self.subTest(user=user):
                for path in ("/quotes", "/quotes/DQ-24102", "/quotes/DQ-24102/audit"):
                    self.get(path, user=user, expect=401)
                self.approve("DQ-24102", user, expect=401)
                self.reject("DQ-24102", user, expect=401)
        self.assert_unchanged("DQ-24102")

    def test_manager_cannot_go_before_the_specialist(self):
        self.approve("DQ-24102", "U01", expect=403)
        self.assert_unchanged("DQ-24102")

    def test_wrong_approver(self):
        self.approve("DQ-24102", "S01")
        for user in ("S03", "U02", "U03", "U04", "U05"):
            with self.subTest(user=user):
                self.approve("DQ-24102", user, expect=403)
                self.reject("DQ-24102", user, expect=403)
        self.approve("DQ-24102", "U01")
        self.approve("DQ-24102", "U05", expect=403)  # only a specialist signs off
        self.assert_unchanged("DQ-24102", entries=3)

    def test_manager_who_is_out_cannot_approve(self):
        self.approve("DQ-24106", "S01")
        self.approve("DQ-24106", "U02", expect=403)
        self.assertEqual(self.approve("DQ-24106", "U04")["status"], "pending_sign_off")

    def test_preparer(self):
        self.approve("DQ-24102", "S02", expect=403)  # S02 prepared it
        self.reject("DQ-24102", "S02", expect=403)
        self.approve("DQ-24102", "S01")
        self.approve("DQ-24102", "U01")
        self.approve("DQ-24102", "S02", expect=403)  # nor the final sign-off
        self.approve("DQ-24101", "S01", expect=403)  # nor a specialist-only quote
        self.assert_unchanged("DQ-24102", entries=3)

    def test_double_approvals(self):
        self.approve("DQ-24102", "S01")
        self.assertIn("already approved", self.approve("DQ-24102", "S01", expect=409)["detail"])
        self.approve("DQ-24102", "U01")
        self.assertIn("already approved", self.approve("DQ-24102", "U01", expect=409)["detail"])
        self.approve("DQ-24102", "S01")
        for user in ("S01", "S03", "U01"):
            self.approve("DQ-24102", user, expect=409)
            self.reject("DQ-24102", user, expect=409)
        self.assert_unchanged("DQ-24102", entries=4)

    def test_simultaneous_approvals_count_once(self):
        start, codes = threading.Barrier(6), []

        def click():
            start.wait()
            response = self.client.post("/quotes/DQ-24101/approve", headers={"X-User-Id": "S02"})
            codes.append(response.status_code)

        threads = [threading.Thread(target=click) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(codes), [200] + [409] * 5)
        self.assert_unchanged("DQ-24101", entries=2)

    def test_duplicate_cannot_be_approved(self):
        self.assertIn("duplicate of DQ-24102", self.approve("DQ-24110", "S01", expect=409)["detail"])


class NotesTest(ApiTest):
    def test_every_flag_needs_a_note(self):
        self.load()
        both = {"line-3-low_confidence": "Checked the RFQ", "line-6-stale_stock": "Called Dallas"}
        for notes in ({}, {"line-3-low_confidence": "Checked the RFQ"}, {**both, "line-6-stale_stock": "  "}):
            with self.subTest(notes=notes):
                self.assertIn("line-6-stale_stock", self.approve("DQ-24109", "S01", expect=422, flag_notes=notes)["detail"])
        self.approve("DQ-24109", "S01", expect=422, flag_notes={**both, "line-9-typo": "x"})
        self.assertEqual(self.approve("DQ-24109", "S01", flag_notes=both)["status"], "pending_approval")
        self.assertEqual(self.audit("DQ-24109")[-1]["details"], {"flag_notes": both})

    def test_unavailable_stock_needs_a_note(self):
        self.load(DRAFTS[0], stock=StockDown())
        quote = self.get("/quotes/DQ-24101")
        self.assertEqual({f["message"] for f in quote["specialist_review_flags"]}, {"stock unavailable after retries"})
        self.approve("DQ-24101", "S02", expect=422)
        notes = {f["id"]: "Checked the stock by phone" for f in quote["specialist_review_flags"]}
        self.assertEqual(self.approve("DQ-24101", "S02", flag_notes=notes)["status"], "approved")


class RejectTest(ApiTest):
    def test_rejection_returns_the_quote_and_approvals_start_again(self):
        self.load()
        self.approve("DQ-24102", "S01")
        self.approve("DQ-24102", "U01")
        self.reject("DQ-24102", "S01", expect=422, reason="  ")
        quote = self.reject("DQ-24102", "S01")
        self.assertEqual((quote["status"], quote["locked"]), ("returned", False))
        self.reject("DQ-24102", "S01", expect=409)
        self.approve("DQ-24102", "S01", expect=422)  # must explain why it is sent again
        self.approve("DQ-24102", "S01", note="Customer confirmed the volume")
        self.approve("DQ-24102", "S03", expect=403)  # the earlier manager approval no longer counts
        self.approve("DQ-24102", "U01")
        self.assertEqual(self.approve("DQ-24102", "S03")["status"], "approved")
        self.assertEqual([e["action"] for e in self.audit("DQ-24102")],
                         ["received", "reviewed", "approved", "rejected", "reviewed", "approved", "signed_off"])


class ContractRecheckTest(ApiTest):
    def ready_for_sign_off(self):
        self.load()
        self.approve("DQ-24107", "S02", flag_notes=EXPIRED)
        self.approve("DQ-24107", "U01")

    def assert_stopped(self, user, draft_id="DQ-24107", **body):
        response = self.approve(draft_id, user, expect=409, **body)
        self.assertEqual(response["quote"]["status"], "stopped")
        self.assertEqual(self.status(draft_id), "stopped")  # saved, although the request was refused
        entry = self.audit(draft_id)[-1]
        self.assertEqual((entry["actor"], entry["action"], entry["details"]["attempted_by"]),
                         ("system", "stopped", user))
        self.approve(draft_id, user, expect=409)

    def test_contract_expired_before_the_final_sign_off(self):
        self.ready_for_sign_off()
        self.clock.set("2027-01-01T09:00:00-06:00")
        self.assert_stopped("S02")

    def test_contract_still_valid_on_its_last_day(self):
        self.ready_for_sign_off()
        self.clock.set("2026-12-31T23:59:00-06:00")
        self.assertEqual(self.approve("DQ-24107", "S02")["status"], "approved")

    def test_contract_price_changed_in_the_export(self):
        self.ready_for_sign_off()
        self.edit_export("contract_prices.csv", "C1003,RL159429,39.10", "C1003,RL159429,41.00")
        self.assert_stopped("S02")

    def test_specialist_only_quote_is_checked_too(self):
        item = {**DRAFTS[6], "draft_id": "D1", "proposed_discount_pct": 0, "lines": [line("RL159429", 1)]}
        self.load(item)
        self.clock.set("2027-01-01T09:00:00-06:00")
        self.assert_stopped("S02", "D1")

    def test_quote_without_contract_prices_is_not_stopped(self):
        self.load()
        self.clock.set("2027-01-01T09:00:00-06:00")
        self.assertEqual(self.approve("DQ-24101", "S02")["status"], "approved")


class StorageTest(ApiTest):
    def test_audit_log_from_start_to_finish(self):
        self.load()
        for now, user, body in (("2026-10-12T09:45:00-05:00", "S02", {"flag_notes": EXPIRED}),
                                ("2026-10-12T10:10:00-05:00", "U01", {"note": "Fine for this volume"}),
                                ("2026-10-12T10:30:00-05:00", "S02", {})):
            self.clock.set(now)
            self.approve("DQ-24107", user, **body)
        entries = self.audit("DQ-24107")
        self.assertEqual(
            [(e["at"][11:16], e["actor"], e["action"], e["status_before"], e["status_after"]) for e in entries],
            [("14:30", "system", "received", None, "needs_specialist"),
             ("14:45", "S02", "reviewed", "needs_specialist", "pending_approval"),
             ("15:10", "U01", "approved", "pending_approval", "pending_sign_off"),
             ("15:30", "S02", "signed_off", "pending_sign_off", "approved")])
        self.assertEqual(entries[1]["details"], {"flag_notes": EXPIRED})
        self.assertEqual(entries[2]["details"], {"note": "Fine for this volume"})

    def test_history_cannot_be_changed(self):
        self.load()
        self.approve("DQ-24101", "S02")
        for table in ("audit_log", "approvals"):
            rows = self.sql(f"SELECT * FROM {table}")
            marks = ", ".join("?" * len(rows[0]))
            for statement, values in ((f"UPDATE {table} SET at = 'x'", ()), (f"DELETE FROM {table}", ()),
                                      (f"INSERT OR REPLACE INTO {table} VALUES ({marks})", rows[0])):
                with self.subTest(statement), self.assertRaises(sqlite3.IntegrityError):
                    self.sql(statement, *values)
            self.assertEqual(self.sql(f"SELECT * FROM {table}"), rows)
        [quote] = self.sql("SELECT * FROM quotes WHERE draft_id = 'DQ-24101'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql(f"INSERT OR REPLACE INTO quotes VALUES ({', '.join('?' * len(quote))})", *quote)

    def test_locked_quote_cannot_be_changed(self):
        self.load()
        self.approve("DQ-24102", "S01")
        self.approve("DQ-24102", "U01")
        for column in ("net_total", "discount_pct", "lines", "draft", "approver_id"):
            with self.subTest(column), self.assertRaisesRegex(sqlite3.IntegrityError, "locked"):
                self.sql(f"UPDATE quotes SET {column} = '1' WHERE draft_id = 'DQ-24102'")
        self.approve("DQ-24102", "S01")
        for statement in ("UPDATE quotes SET locked = 0", "UPDATE quotes SET status = 'returned'", "DELETE FROM quotes"):
            with self.subTest(statement), self.assertRaises(sqlite3.IntegrityError):
                self.sql(f"{statement} WHERE draft_id = 'DQ-24102'")

    def test_reprocessing_keeps_approvals_and_makes_no_duplicate(self):
        self.load()
        self.approve("DQ-24101", "S02")
        before = self.audit("DQ-24101")
        self.load()
        self.assertEqual(len(self.get("/quotes")["quotes"]), 10)
        self.assertEqual(self.status("DQ-24101"), "approved")
        self.assertEqual(self.audit("DQ-24101"), before)

    def test_reporting_database_is_never_written(self):
        contents = lambda: {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                            for p in self.settings.reporting_db.iterdir()}
        before = contents()
        self.load()
        self.approve("DQ-24107", "S02", flag_notes=EXPIRED)
        self.approve("DQ-24107", "U01")
        self.approve("DQ-24107", "S02")
        self.assertEqual(contents(), before)


if __name__ == "__main__":
    unittest.main()

"""Route and save every sample draft, then show the results.

Drafts that are already saved keep their saved result. Use another --db file to start fresh.

Usage: python -m ridgeline.show_drafts --now 2026-10-12T09:30:00-05:00
"""
import argparse
import json
import logging
from dataclasses import replace
from pathlib import Path

from .clock import Clock
from .config import PROJECT_ROOT, Settings
from .reporting_db import ReportingDb
from .routing import route_drafts
from .rules import Rules
from .stock_client import StockClient
from .store import QuoteStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Show how every sample draft is routed.")
    parser.add_argument("--now", help="fixed current time with offset; overrides RIDGELINE_NOW")
    parser.add_argument("--db", type=Path, help="SQLite file for saved quotes; overrides RIDGELINE_DB")
    args = parser.parse_args()
    logging.basicConfig(format="%(levelname)s: %(message)s")

    settings = Settings.from_env()
    if args.now:
        settings = replace(settings, now=args.now)
    if args.db:
        settings = replace(settings, quote_db=args.db)
    db = ReportingDb.load(settings.reporting_db)
    drafts = json.loads((PROJECT_ROOT / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]
    clock = Clock(settings.now, settings.timezone)
    rules = Rules.load(settings.rules_file)
    with QuoteStore(settings.quote_db) as store:
        records = route_drafts(drafts, db, StockClient(settings), rules, clock, store)

    for item in records:
        approver = "-"
        if item.approver_id:
            approver = f"{item.approver_id} {db.approvers[item.approver_id].name}"
            if item.covering_for:
                approver += f" (for {db.approvers[item.covering_for].name})"
        saved = "  (already saved)" if item.already_saved else ""
        discount = f"{item.effective_discount * 100:.3f}%"
        print(f"{item.draft_id}  {item.net_total:>10,}  {discount:>8}  {item.status.value:<21}  "
              f"approver: {approver}  [{item.reason}]{saved}")
        for label, entries in (("flag", item.specialist_review_flags), ("warning", item.warnings)):
            for entry in entries:
                print(f"    {label}: {f'line {entry.line}' if entry.line else 'quote'}: {entry.message}")


if __name__ == "__main__":
    main()

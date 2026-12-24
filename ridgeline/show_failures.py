"""Show what happens when the stock API is down and when the reporting export is old.

Usage: python -m ridgeline.show_failures

It starts its own copy of the mock stock API and keeps quotes in memory.
It never writes outputs/routing_results.json or the quote database.
"""
import json
import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from http.server import ThreadingHTTPServer

import mock_stock_api

from .clock import Clock
from .config import POLICY_NOW, PROJECT_ROOT, Settings
from .reporting_db import ReportingDb
from .routing import route_drafts
from .rules import Rules
from .stock_client import StockClient
from .store import QuoteStore

DRAFT_ID = "DQ-24102"  # has no flags when everything works
LATER = "2026-10-12T15:00:00-05:00"  # the export is 37 hours old; the limit is 36


def main(sleep: Callable[[float], None] = time.sleep) -> None:
    logging.basicConfig(format="  %(message)s", stream=sys.stdout, force=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), mock_stock_api.H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    normal_failure_rate = mock_stock_api.FAIL
    try:
        settings = replace(Settings.from_env(), stock_api_url=f"http://127.0.0.1:{server.server_port}")
        print(f"1. Stock API down: every request returns 503 ({DRAFT_ID}, {POLICY_NOW})")
        mock_stock_api.FAIL = 1.0
        _route_and_print(settings, POLICY_NOW, sleep)

        print(f"\n2. Old reporting data: stock API works, export is 37 hours old ({DRAFT_ID}, {LATER})")
        mock_stock_api.FAIL = 0.0
        _route_and_print(settings, LATER, sleep)
    finally:
        mock_stock_api.FAIL = normal_failure_rate
        server.shutdown()
        server.server_close()


def _route_and_print(settings: Settings, now: str, sleep: Callable[[float], None]) -> None:
    drafts = json.loads((PROJECT_ROOT / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]
    draft = next(d for d in drafts if d["draft_id"] == DRAFT_ID)
    with QuoteStore(":memory:") as store:
        [record] = route_drafts(
            [draft], ReportingDb.load(settings.reporting_db), StockClient(settings, sleep),
            Rules.load(settings.rules_file), Clock(now, settings.timezone), store,
        )
    print(f"  Still priced and routed: net total {record.net_total}, approver {record.approver_id}")
    print(f"  Status: {record.status.value}")
    print("  specialist_review_flags:")
    for flag in record.specialist_review_flags:
        print(f"    - {'quote' if flag.line is None else f'line {flag.line}'}: {flag.message}")


if __name__ == "__main__":
    main()

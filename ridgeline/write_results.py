"""Route the 10 sample drafts at the policy's time and write outputs/routing_results.json.

Usage: python -m ridgeline.write_results     (the stock API must be running)

It always starts from an empty in-memory store, so earlier runs cannot affect the result.
"""
import json
import logging
import re
import sys
from decimal import ROUND_HALF_UP, Decimal

from .clock import Clock
from .config import POLICY_NOW, PROJECT_ROOT, Settings
from .flags import STOCK_UNAVAILABLE
from .records import QuoteRecord, Status, Tier
from .reporting_db import ReportingDb
from .routing import route_drafts
from .rules import Rules
from .stock_client import StockClient
from .store import QuoteStore

RESULTS_FILE = PROJECT_ROOT / "outputs" / "routing_results.json"


def result(record: QuoteRecord) -> dict:
    if record.status is Status.DUPLICATE:
        status = "duplicate"
    else:
        status = "specialist_only" if record.tier is Tier.SPECIALIST else "approver_required"
    return {
        "draft_id": record.draft_id,
        "status": status,
        "net_total": _two_decimals(record.net_total),
        "effective_discount_pct": _two_decimals(record.effective_discount * 100),
        "approver_id": record.approver_id,
        "specialist_review_flags": [
            {"line": flag.line, "reason": flag.message} for flag in record.specialist_review_flags
        ],
        "duplicate_of": record.duplicate_of,
    }


def to_json(results: list[dict]) -> str:
    """Write the two Decimal fields as JSON numbers that keep both decimals, for example 2191.00."""
    text = json.dumps(results, indent=2, default=str)
    return re.sub(r'"(net_total|effective_discount_pct)": "(-?[\d.]+)"', r'"\1": \2', text) + "\n"


def _two_decimals(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def main() -> None:
    logging.basicConfig(format="%(levelname)s: %(message)s")
    settings = Settings.from_env()
    drafts = json.loads((PROJECT_ROOT / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]
    with QuoteStore(":memory:") as store:
        records = route_drafts(
            drafts, ReportingDb.load(settings.reporting_db), StockClient(settings),
            Rules.load(settings.rules_file), Clock(POLICY_NOW, settings.timezone), store,
        )
    if any(flag.code == STOCK_UNAVAILABLE for r in records for flag in r.specialist_review_flags):
        sys.exit("The stock API did not answer, so no results were written. Start mock_stock_api.py and try again.")
    by_id = {record.draft_id: record for record in records}
    RESULTS_FILE.parent.mkdir(exist_ok=True)
    text = to_json([result(by_id[draft["draft_id"]]) for draft in drafts])
    RESULTS_FILE.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {len(drafts)} results to {RESULTS_FILE}")


if __name__ == "__main__":
    main()

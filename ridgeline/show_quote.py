"""Show how a draft is priced.

Usage: python -m ridgeline.show_quote DQ-24107 --now 2026-10-12T09:30:00-05:00
"""
import argparse
import json
import logging
from dataclasses import replace

from .checks import check_lines
from .clock import Clock
from .config import PROJECT_ROOT, Settings
from .pricing import price_quote
from .reporting_db import ReportingDb
from .rules import Rules
from .stock_client import StockClient, StockStatus


def main() -> None:
    parser = argparse.ArgumentParser(description="Show how a draft quote is priced.")
    parser.add_argument("draft_id")
    parser.add_argument("--now", help="fixed current time with offset; overrides RIDGELINE_NOW")
    args = parser.parse_args()
    logging.basicConfig(format="%(levelname)s: %(message)s")

    settings = Settings.from_env()
    if args.now:
        settings = replace(settings, now=args.now)
    clock = Clock(settings.now, settings.timezone)
    drafts = json.loads((PROJECT_ROOT / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]
    draft = next((d for d in drafts if d["draft_id"] == args.draft_id), None)
    if draft is None:
        parser.error(f"no draft {args.draft_id}")

    db = ReportingDb.load(settings.reporting_db)
    rules = Rules.load(settings.rules_file)
    quote = price_quote(draft, db, clock, rules.export_max_age)
    stock = StockClient(settings).get_stock(line.part_number for line in quote.lines)
    line_flags, warnings = check_lines(draft["lines"], stock, clock.now(), rules)
    flags = quote.flags + line_flags

    customer = db.customers[quote.customer_id]
    print(f"{quote.draft_id}  {customer.name} ({customer.customer_id}, {customer.region})")
    print(f"Time used: {clock.now().isoformat()}   Proposed discount: {quote.discount_pct}%\n")
    row = "{:<4} {:<9} {:>4} {:>9} {:>17} {:>9} {:<8} {:>10} {:>10} {:>9} {:>10}  {}"
    print(row.format("Line", "Part", "Qty", "List", "Contract", "Used", "Source",
                     "At list", "Subtotal", "Discount", "Net", "Stock"))
    for line in quote.lines:
        contract = "-"
        if line.contract:
            contract = f"{line.contract.price}" + (" (expired)" if line.price_source == "list" else "")
        result = stock[line.part_number]
        on_hand = result.on_hand if result.status is StockStatus.FOUND else result.status.value
        print(row.format(line.line, line.part_number, line.quantity, f"{line.list_price:.2f}", contract,
                         f"{line.unit_price:.2f}", line.price_source, f"{line.list_total:.2f}",
                         f"{line.subtotal:.2f}", f"{line.discount:.3f}", f"{line.net_total:.3f}", on_hand))
    print(f"\nTotal at list price:  {quote.list_total:.2f}")
    print(f"Subtotal:             {quote.subtotal:.2f}")
    print(f"Net total:            {quote.net_total}  (exact {quote.exact_net_total:.3f})")
    print(f"Effective discount:   {quote.effective_discount * 100:.4f}%")
    print("\nspecialist_review_flags:")
    for flag in flags:
        print(f"  - {f'line {flag.line}' if flag.line else 'quote'}: {flag.message}")
    if not flags:
        print("  none")
    for warning in warnings:
        print(f"Warning, line {warning.line}: {warning.message}")


if __name__ == "__main__":
    main()

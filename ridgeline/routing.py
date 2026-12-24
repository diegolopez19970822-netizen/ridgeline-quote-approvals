"""Decide who must approve each draft, following approval_rules.md and DECISIONS.md."""
import logging
from datetime import date

from .approvers import assigned_approver, available_approver, check_approvers
from .checks import check_lines
from .clock import Clock, parse_timestamp
from .flags import ReviewFlag
from .pricing import PricedQuote, price_quote
from .records import QuoteLine, QuoteRecord, Status, Tier
from .reporting_db import ReportingDb
from .rules import Rules
from .stock_client import StockClient
from .store import Original, QuoteStore

log = logging.getLogger(__name__)


def required_tier(quote: PricedQuote, rules: Rules) -> tuple[Tier, str]:
    """Pick the tier from the unrounded discount and the net total. The highest tier wins."""
    discount_pct = quote.effective_discount * 100
    if discount_pct > rules.manager_max_discount_pct:
        return Tier.VP_SALES, f"discount over {rules.manager_max_discount_pct}%"
    if quote.net_total >= rules.manager_min_net_total:
        return Tier.REGIONAL_MANAGER, f"net total {rules.manager_min_net_total:,} or more"
    if discount_pct > rules.specialist_max_discount_pct:
        return Tier.REGIONAL_MANAGER, f"discount over {rules.specialist_max_discount_pct}%"
    return Tier.SPECIALIST, "within specialist limits"


def route_drafts(
    drafts: list[dict], db: ReportingDb, stock_client: StockClient, rules: Rules, clock: Clock, store: QuoteStore
) -> list[QuoteRecord]:
    """Price, check, route and save drafts, in the order they were received.

    A draft that is already saved keeps its saved result and is not calculated again.
    """
    check_approvers(db)
    drafts = sorted(drafts, key=lambda d: parse_timestamp(d["created_at"]))
    new_ids = {draft["draft_id"] for draft in drafts if store.find_saved(draft) is None}
    # Fetch stock before taking the database lock: a slow API must not block other runs.
    stock = stock_client.get_stock(
        item["part_number"] for draft in drafts if draft["draft_id"] in new_ids for item in draft["lines"]
    )
    records = []
    for draft in drafts:
        with store.transaction():
            record = store.find_saved(draft)
            if record is None:
                quote = price_quote(draft, db, clock, rules.export_max_age)
                original = store.find_original(draft, rules.duplicate_window)
                if original:
                    record = _duplicate(draft, quote, original)
                else:
                    line_flags, warnings = check_lines(draft["lines"], stock, clock.now(), rules)
                    record = _route(draft, quote, quote.flags + line_flags, warnings, db, rules, clock.today())
                store.save(draft, record, clock.now())
        records.append(record)
    return records


def _duplicate(draft: dict, quote: PricedQuote, original: Original) -> QuoteRecord:
    reason = f"duplicate of {original.draft_id}"
    if original.discount_pct != quote.discount_pct:
        reason += f"; discount was {original.discount_pct}%, now {quote.discount_pct}%"
    return QuoteRecord(**_priced(draft, quote), status=Status.DUPLICATE, reason=reason, duplicate_of=original.draft_id)


def _route(
    draft: dict,
    quote: PricedQuote,
    flags: tuple[ReviewFlag, ...],
    warnings: tuple[ReviewFlag, ...],
    db: ReportingDb,
    rules: Rules,
    today: date,
) -> QuoteRecord:
    status = Status.NEEDS_SPECIALIST if flags else Status.READY_FOR_REVIEW
    tier, reason = required_tier(quote, rules)
    approver_id = covering_for = None
    if tier is not Tier.SPECIALIST:
        region = db.customers[quote.customer_id].region
        assigned = assigned_approver(tier, region, db)
        approver_id = available_approver(assigned, db, today)
        if approver_id is None:
            status = Status.NO_APPROVER
            log.error("%s is on hold: no %s available for %s", quote.draft_id, tier.value, region)
        elif approver_id != assigned:
            covering_for = assigned
    return QuoteRecord(
        **_priced(draft, quote),
        status=status,
        tier=tier,
        reason=reason,
        approver_id=approver_id,
        covering_for=covering_for,
        specialist_review_flags=flags,
        warnings=warnings,
    )


def _priced(draft: dict, quote: PricedQuote) -> dict:
    return {
        "draft_id": quote.draft_id,
        "rfq_id": draft["rfq_id"],
        "prepared_by": draft["prepared_by"],
        "customer_id": quote.customer_id,
        "discount_pct": quote.discount_pct,
        "net_total": quote.net_total,
        "effective_discount": quote.effective_discount,
        "lines": tuple(
            QuoteLine(
                line=line.line,
                part_number=line.part_number,
                description=line.description,
                quantity=line.quantity,
                list_price=line.list_price,
                unit_price=line.unit_price,
                price_source=line.price_source,
            )
            for line in quote.lines
        ),
    }

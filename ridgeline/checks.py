"""Line checks. Flags need a specialist; warnings are for information only."""
from collections import Counter
from datetime import datetime
from decimal import Decimal

from .flags import (
    LOW_CONFIDENCE,
    NOT_IN_STOCK_API,
    OUT_OF_STOCK,
    PARTIAL_STOCK,
    STALE_STOCK,
    STOCK_UNAVAILABLE,
    ReviewFlag,
)
from .rules import Rules
from .stock_client import StockResult, StockStatus

SPLIT_STOCK = "split_stock"


def check_lines(
    lines: list[dict], stock: dict[str, StockResult], now: datetime, rules: Rules
) -> tuple[tuple[ReviewFlag, ...], tuple[ReviewFlag, ...]]:
    """Return (specialist_review_flags, warnings)."""
    flags: list[ReviewFlag] = []
    warnings: list[ReviewFlag] = []
    # A part can be on several lines, so compare stock with everything the quote needs.
    needed = Counter()
    for item in lines:
        needed[item["part_number"]] += item["quantity"]

    for item in lines:
        number, part = item["line"], item["part_number"]
        confidence = Decimal(str(item["extraction_confidence"]))
        if confidence < rules.min_extraction_confidence:
            flags.append(ReviewFlag(LOW_CONFIDENCE, f"extraction confidence is {confidence}", number))

        result = stock[part]
        if result.status is StockStatus.UNAVAILABLE:
            flags.append(ReviewFlag(STOCK_UNAVAILABLE, "stock unavailable after retries", number))
            continue
        if result.status is StockStatus.NOT_FOUND:
            flags.append(ReviewFlag(NOT_IN_STOCK_API, "part not found in the stock API", number))
            continue
        if now - result.as_of > rules.stock_max_age:
            flags.append(
                ReviewFlag(STALE_STOCK, f"stock reading is stale (taken {result.as_of.isoformat()})", number)
            )
        if result.on_hand <= 0:
            flags.append(ReviewFlag(OUT_OF_STOCK, "out of stock in all warehouses", number))
        elif result.on_hand < needed[part]:
            flags.append(
                ReviewFlag(PARTIAL_STOCK, f"only {result.on_hand} in stock, {needed[part]} needed", number)
            )
        elif max(result.warehouses.values()) < item["quantity"]:
            warnings.append(
                ReviewFlag(SPLIT_STOCK, f"no single warehouse has {item['quantity']}; split shipment", number)
            )
    return tuple(flags), tuple(warnings)

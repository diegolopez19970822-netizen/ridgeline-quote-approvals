"""Items that go into a quote's specialist_review_flags."""
from dataclasses import dataclass

EXPIRED_CONTRACT = "expired_contract"
STALE_EXPORT = "stale_export"
STALE_STOCK = "stale_stock"
STOCK_UNAVAILABLE = "stock_unavailable"


@dataclass(frozen=True)
class ReviewFlag:
    code: str
    message: str
    line: int | None = None  # None: applies to the whole quote

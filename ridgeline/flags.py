"""Items that go into a quote's specialist_review_flags."""
from dataclasses import dataclass

CONTRACT_NOT_VALID = "contract_not_valid"  # found by the check before the last approval
EXPIRED_CONTRACT = "expired_contract"
LOW_CONFIDENCE = "low_confidence"
NOT_IN_STOCK_API = "not_in_stock_api"
OUT_OF_STOCK = "out_of_stock"
PARTIAL_STOCK = "partial_stock"
STALE_EXPORT = "stale_export"
STALE_STOCK = "stale_stock"
STOCK_UNAVAILABLE = "stock_unavailable"


@dataclass(frozen=True)
class ReviewFlag:
    code: str
    message: str
    line: int | None = None  # None: applies to the whole quote

    @property
    def id(self) -> str:
        """Identifies the flag within its quote, for example line-1-expired_contract."""
        return f"quote-{self.code}" if self.line is None else f"line-{self.line}-{self.code}"

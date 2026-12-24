"""A routed quote, as it is saved and shown."""
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum

from .flags import ReviewFlag


class Tier(Enum):
    SPECIALIST = "specialist"
    REGIONAL_MANAGER = "regional_manager"
    VP_SALES = "vp_sales"


class Status(Enum):
    READY_FOR_REVIEW = "ready_for_review"  # no flags; the normal specialist review comes next
    NEEDS_SPECIALIST = "needs_specialist"  # a specialist must resolve the flags before routing
    PENDING_APPROVAL = "pending_approval"  # reviewed; waiting for the manager or VP
    PENDING_SIGN_OFF = "pending_sign_off"  # manager or VP approved; waiting for the final sign-off
    APPROVED = "approved"  # finished and locked
    RETURNED = "returned"  # rejected; back with the specialists
    STOPPED = "stopped"  # a contract price stopped being valid before the last approval
    NO_APPROVER = "no_approver_available"  # held: the approver and every backup are away
    DUPLICATE = "duplicate"  # linked to the original; no approval request


@dataclass(frozen=True)
class QuoteLine:
    line: int
    part_number: str
    description: str
    quantity: int
    list_price: Decimal
    unit_price: Decimal
    price_source: str  # "contract" or "list"


@dataclass(frozen=True)
class QuoteRecord:
    draft_id: str
    rfq_id: str
    customer_id: str
    prepared_by: str
    discount_pct: Decimal
    net_total: Decimal
    effective_discount: Decimal
    lines: tuple[QuoteLine, ...]
    status: Status
    tier: Tier | None = None
    reason: str = ""
    approver_id: str | None = None  # manager or VP; None for specialist-only quotes
    covering_for: str | None = None  # set when approver_id is a backup
    duplicate_of: str | None = None
    specialist_review_flags: tuple[ReviewFlag, ...] = ()
    warnings: tuple[ReviewFlag, ...] = ()
    locked: bool = False
    round: int = 1  # goes up after each rejection, so approvals start again
    already_saved: bool = field(default=False, compare=False)  # True when read back from the store

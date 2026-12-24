"""Quote pricing. All money is Decimal and stays unrounded until it is displayed."""
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from .clock import Clock
from .flags import EXPIRED_CONTRACT, STALE_EXPORT, ReviewFlag
from .reporting_db import ContractPrice, ReportingDb

CENT = Decimal("0.01")


class PricingError(ValueError):
    """The draft cannot be priced, for example because the part is not in the catalog."""


@dataclass(frozen=True)
class PricedLine:
    line: int
    part_number: str
    description: str
    quantity: int
    list_price: Decimal
    contract: ContractPrice | None  # valid or expired, for display
    unit_price: Decimal
    price_source: str  # "contract" or "list"
    discount_pct: Decimal

    @property
    def list_total(self) -> Decimal:
        return self.list_price * self.quantity

    @property
    def subtotal(self) -> Decimal:
        return self.unit_price * self.quantity

    @property
    def discount(self) -> Decimal:
        return self.subtotal * self.discount_pct / 100

    @property
    def net_total(self) -> Decimal:
        return self.subtotal - self.discount


@dataclass(frozen=True)
class PricedQuote:
    draft_id: str
    customer_id: str
    discount_pct: Decimal
    lines: tuple[PricedLine, ...]
    flags: tuple[ReviewFlag, ...]

    @property
    def list_total(self) -> Decimal:
        return sum((line.list_total for line in self.lines), Decimal(0))

    @property
    def subtotal(self) -> Decimal:
        return sum((line.subtotal for line in self.lines), Decimal(0))

    @property
    def exact_net_total(self) -> Decimal:
        return sum((line.net_total for line in self.lines), Decimal(0))

    @property
    def net_total(self) -> Decimal:
        """Rounded to the cent. Only the quote total is rounded (decision 14)."""
        return self.exact_net_total.quantize(CENT, rounding=ROUND_HALF_UP)

    @property
    def effective_discount(self) -> Decimal:
        """Unrounded fraction, including contract savings (policy rule 6)."""
        return 1 - self.exact_net_total / self.list_total


def price_quote(draft: dict, db: ReportingDb, clock: Clock, export_max_age: timedelta) -> PricedQuote:
    customer_id = draft["customer_id"]
    if customer_id not in db.customers:
        raise PricingError(f"unknown customer {customer_id}")
    if not draft["lines"]:
        raise PricingError(f"{draft['draft_id']} has no lines")
    discount_pct = Decimal(str(draft["proposed_discount_pct"]))
    if not 0 <= discount_pct <= 100:
        raise PricingError(f"discount must be between 0 and 100, got {discount_pct}")

    now, today = clock.now(), clock.today()
    flags: list[ReviewFlag] = []
    if now - db.exported_at > export_max_age:
        flags.append(
            ReviewFlag(STALE_EXPORT, f"reporting database export is stale (exported {db.exported_at.isoformat()})")
        )

    lines = []
    for item in draft["lines"]:
        part_number, quantity = item["part_number"], item["quantity"]
        product = db.products.get(part_number)
        if product is None:
            raise PricingError(f"part {part_number} is not in the catalog")
        if type(quantity) is not int or quantity <= 0:
            raise PricingError(f"quantity for {part_number} must be a positive whole number, got {quantity!r}")

        contracts = db.contracts.get((customer_id, part_number), ())
        valid = [c for c in contracts if c.is_valid_on(today)]
        expired = [c for c in contracts if c.valid_to < today]
        contract = None
        if valid:
            contract = max(valid, key=lambda c: c.valid_from)
        elif expired:
            contract = max(expired, key=lambda c: c.valid_to)
            flags.append(
                ReviewFlag(
                    EXPIRED_CONTRACT,
                    f"contract price {contract.price} expired on {contract.valid_to}; list price used",
                    item["line"],
                )
            )
        lines.append(
            PricedLine(
                line=item["line"],
                part_number=part_number,
                description=product.description,
                quantity=quantity,
                list_price=product.list_price,
                contract=contract,
                unit_price=contract.price if valid else product.list_price,
                price_source="contract" if valid else "list",
                discount_pct=discount_pct,
            )
        )
    return PricedQuote(draft["draft_id"], customer_id, discount_pct, tuple(lines), tuple(flags))

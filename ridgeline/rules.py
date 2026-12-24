"""Approval rules, loaded from approval_config.toml."""
import tomllib
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path


class RulesError(ValueError):
    """The rules file is incomplete or contradicts itself."""


@dataclass(frozen=True)
class Rules:
    specialist_max_discount_pct: Decimal
    manager_max_discount_pct: Decimal
    manager_min_net_total: Decimal
    min_extraction_confidence: Decimal
    stock_max_age: timedelta
    export_max_age: timedelta
    duplicate_window: timedelta
    final_sign_off: bool
    preparer_can_approve: bool

    def __post_init__(self):
        if not 0 <= self.specialist_max_discount_pct <= self.manager_max_discount_pct <= 100:
            raise RulesError("discount thresholds must satisfy 0 <= specialist <= manager <= 100")
        if type(self.final_sign_off) is not bool or type(self.preparer_can_approve) is not bool:
            raise RulesError("sign_off settings must be true or false")

    @classmethod
    def load(cls, path: Path) -> "Rules":
        with path.open("rb") as file:
            data = tomllib.load(file, parse_float=Decimal)
        try:
            thresholds, limits, sign_off = data["thresholds"], data["time_limits"], data["sign_off"]
            return cls(
                specialist_max_discount_pct=Decimal(thresholds["specialist_max_discount_pct"]),
                manager_max_discount_pct=Decimal(thresholds["manager_max_discount_pct"]),
                manager_min_net_total=Decimal(thresholds["manager_min_net_total"]),
                min_extraction_confidence=Decimal(thresholds["min_extraction_confidence"]),
                stock_max_age=timedelta(hours=float(limits["stock_max_age_hours"])),
                export_max_age=timedelta(hours=float(limits["export_max_age_hours"])),
                duplicate_window=timedelta(hours=float(limits["duplicate_window_hours"])),
                final_sign_off=sign_off["final_specialist_sign_off"],
                preparer_can_approve=sign_off["preparer_can_approve"],
            )
        except KeyError as error:
            raise RulesError(f"{path.name} is missing {error}") from error

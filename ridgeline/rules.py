"""Approval rules, loaded from approval_config.toml."""
import tomllib
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from .reporting_db import ReportingDb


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
    vp_sales: str
    regional_managers: dict[str, str]  # region -> approver_id

    def __post_init__(self):
        if not 0 <= self.specialist_max_discount_pct <= self.manager_max_discount_pct <= 100:
            raise RulesError("discount thresholds must satisfy 0 <= specialist <= manager <= 100")

    @classmethod
    def load(cls, path: Path) -> "Rules":
        with path.open("rb") as file:
            data = tomllib.load(file, parse_float=Decimal)
        try:
            thresholds, limits, approvers = data["thresholds"], data["time_limits"], data["approvers"]
            return cls(
                specialist_max_discount_pct=Decimal(thresholds["specialist_max_discount_pct"]),
                manager_max_discount_pct=Decimal(thresholds["manager_max_discount_pct"]),
                manager_min_net_total=Decimal(thresholds["manager_min_net_total"]),
                min_extraction_confidence=Decimal(thresholds["min_extraction_confidence"]),
                stock_max_age=timedelta(hours=float(limits["stock_max_age_hours"])),
                export_max_age=timedelta(hours=float(limits["export_max_age_hours"])),
                duplicate_window=timedelta(hours=float(limits["duplicate_window_hours"])),
                vp_sales=approvers["vp_sales"],
                regional_managers=dict(approvers["regional_managers"]),
            )
        except KeyError as error:
            raise RulesError(f"{path.name} is missing {error}") from error

    def check_against(self, db: ReportingDb) -> None:
        """Reject approver IDs, here or as backups in approvers.csv, that do not exist."""
        used = {self.vp_sales, *self.regional_managers.values()}
        used |= {a.backup_approver_id for a in db.approvers.values() if a.backup_approver_id}
        unknown = sorted(used - db.approvers.keys())
        if unknown:
            raise RulesError(f"approvers not in the reporting database: {', '.join(unknown)}")

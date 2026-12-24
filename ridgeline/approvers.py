"""Who approves what. People, roles, backups and absences come only from approvers.csv."""
from collections import Counter
from datetime import date

from .records import Tier
from .reporting_db import ReportingDb

SPECIALIST_ROLE = "quote_specialist"


class ApproverDataError(ValueError):
    """approvers.csv does not say clearly who approves."""


def check_approvers(db: ReportingDb) -> None:
    """Reject unknown backups and unclear assignments before anything is routed."""
    people = db.approvers.values()
    unknown = sorted({a.backup_approver_id for a in people if a.backup_approver_id} - db.approvers.keys())
    if unknown:
        raise ApproverDataError(f"unknown backups in approvers.csv: {', '.join(unknown)}")
    vps = [a.approver_id for a in people if a.role == Tier.VP_SALES.value]
    if len(vps) != 1:
        raise ApproverDataError(f"approvers.csv must have exactly one vp_sales, found {len(vps)}")
    managers = Counter(a.region for a in people if a.role == Tier.REGIONAL_MANAGER.value)
    shared = sorted(region for region, count in managers.items() if count > 1)
    if shared:
        raise ApproverDataError(f"more than one regional manager for: {', '.join(shared)}")


def assigned_approver(tier: Tier, region: str, db: ReportingDb) -> str | None:
    """The person normally responsible, whether or not they are in the office."""
    for approver in db.approvers.values():
        if approver.role == tier.value and (tier is Tier.VP_SALES or approver.region == region):
            return approver.approver_id
    return None


def available_approver(approver_id: str | None, db: ReportingDb, today: date) -> str | None:
    """Follow the backups to the first person in the office, or None."""
    tried = set()
    while approver_id is not None and approver_id not in tried:
        approver = db.approvers[approver_id]
        if not approver.is_out_on(today):
            return approver_id
        tried.add(approver_id)
        approver_id = approver.backup_approver_id
    return None

"""Approval steps (DECISIONS.md, decision 1).

Specialist review -> manager or VP approval -> specialist final sign-off.
If no manager or VP is needed, the review and the sign-off are one action.
"""
import logging
from dataclasses import replace
from enum import Enum

from .approvers import SPECIALIST_ROLE, assigned_approver, available_approver
from .clock import Clock
from .flags import CONTRACT_NOT_VALID, ReviewFlag
from .records import QuoteRecord, Status, Tier
from .reporting_db import Approver, ReportingDb
from .rules import Rules
from .store import SYSTEM, QuoteStore

log = logging.getLogger(__name__)


class WorkflowError(Exception):
    http_status = 409  # not possible in the quote's current state


class UnknownUser(WorkflowError):
    http_status = 401


class NotAllowed(WorkflowError):
    http_status = 403


class QuoteNotFound(WorkflowError):
    http_status = 404


class NoteRequired(WorkflowError):
    http_status = 422


class Step(Enum):
    REVIEW = "review"
    APPROVAL = "approval"
    SIGN_OFF = "sign_off"


STEP_FOR_STATUS = {
    Status.READY_FOR_REVIEW: Step.REVIEW,
    Status.NEEDS_SPECIALIST: Step.REVIEW,
    Status.RETURNED: Step.REVIEW,
    Status.PENDING_APPROVAL: Step.APPROVAL,
    Status.PENDING_SIGN_OFF: Step.SIGN_OFF,
}
# While in these states, the approver may still change because of absences.
APPROVER_STILL_NEEDED = {
    Status.READY_FOR_REVIEW, Status.NEEDS_SPECIALIST, Status.RETURNED, Status.PENDING_APPROVAL, Status.NO_APPROVER,
}


class Workflow:
    def __init__(self, store: QuoteStore, db: ReportingDb, rules: Rules, clock: Clock):
        self._store = store
        self._db = db
        self._rules = rules
        self._clock = clock

    def user(self, user_id: str | None) -> Approver:
        user = self._db.approvers.get(user_id or "")
        if user is None:
            raise UnknownUser("unknown or missing user ID")
        return user

    def list_quotes(self, status: Status | None = None) -> list[QuoteRecord]:
        records = [self._with_current_approver(record) for record in self._store.all()]
        return [record for record in records if status in (None, record.status)]

    def view(self, draft_id: str) -> QuoteRecord:
        return self._with_current_approver(self._saved(draft_id))

    def audit_log(self, draft_id: str) -> list[dict]:
        self._saved(draft_id)
        return self._store.audit_log(draft_id)

    def approve(
        self, draft_id: str, user_id: str | None, note: str = "", flag_notes: dict[str, str] | None = None
    ) -> QuoteRecord:
        """Complete the current step. The result is STOPPED if a contract price is no longer valid."""
        user, note = self.user(user_id), note.strip()
        flag_notes = {flag_id: text.strip() for flag_id, text in (flag_notes or {}).items()}
        with self._store.transaction():
            record = self._load_for_action(draft_id)
            step = self._step_for(record, user)
            if record.approver_id is None and record.tier is not Tier.SPECIALIST:
                raise WorkflowError(f"{draft_id} is on hold: nobody is available to approve it")
            _check_notes(record, step, note, flag_notes)

            is_last = (
                step is Step.SIGN_OFF
                or record.tier is Tier.SPECIALIST
                or (step is Step.APPROVAL and not self._rules.final_sign_off)
            )
            if is_last:
                problems = self._contract_problems(record)
                if problems:
                    stopped = replace(
                        record,
                        status=Status.STOPPED,
                        specialist_review_flags=record.specialist_review_flags + problems,
                    )
                    self._change(record, stopped, SYSTEM, "stopped", {
                        "attempted_by": user.approver_id, "attempted_step": step.value,
                        "problems": [f"line {p.line}: {p.message}" for p in problems],
                    })
                    return stopped

            if is_last:
                status = Status.APPROVED
            else:
                status = Status.PENDING_APPROVAL if step is Step.REVIEW else Status.PENDING_SIGN_OFF
            action = {Step.REVIEW: "reviewed", Step.APPROVAL: "approved", Step.SIGN_OFF: "signed_off"}[step]
            if step is Step.REVIEW and is_last:
                action = "reviewed_and_signed_off"
            updated = replace(record, status=status, locked=is_last or step is Step.APPROVAL)
            now = self._clock.now()
            self._store.add_approval(record, step.value, user.approver_id, now, note, flag_notes)
            details = {}
            if note:
                details["note"] = note
            if flag_notes:
                details["flag_notes"] = flag_notes
            self._change(record, updated, user.approver_id, action, details)
            return updated

    def reject(self, draft_id: str, user_id: str | None, reason: str) -> QuoteRecord:
        """Return the quote to the specialists. Earlier approvals no longer count."""
        user, reason = self.user(user_id), reason.strip()
        with self._store.transaction():
            record = self._load_for_action(draft_id)
            self._step_for(record, user)
            if record.status is Status.RETURNED:
                raise WorkflowError(f"{draft_id} was already rejected")
            if not reason:
                raise NoteRequired("a reason is required to reject a quote")
            updated = replace(record, status=Status.RETURNED, locked=False, round=record.round + 1)
            self._change(record, updated, user.approver_id, "rejected", {"reason": reason})
            return updated

    def _saved(self, draft_id: str) -> QuoteRecord:
        record = self._store.get(draft_id)
        if record is None:
            raise QuoteNotFound(f"no quote {draft_id}")
        return record

    def _load_for_action(self, draft_id: str) -> QuoteRecord:
        """Load the quote and record it if absences have moved it to another approver."""
        saved = self._saved(draft_id)
        current = self._with_current_approver(saved)
        if current != saved:
            self._change(saved, current, SYSTEM, "rerouted",
                         {"approver_before": saved.approver_id, "approver_after": current.approver_id})
        return current

    def _with_current_approver(self, record: QuoteRecord) -> QuoteRecord:
        """Keep the approver while they are in the office; otherwise choose again."""
        if record.tier in (None, Tier.SPECIALIST) or record.status not in APPROVER_STILL_NEEDED:
            return record
        today = self._clock.today()
        current = self._db.approvers.get(record.approver_id or "")
        if current and not current.is_out_on(today):
            return record
        assigned = assigned_approver(record.tier, self._db.customers[record.customer_id].region, self._db)
        approver_id = available_approver(assigned, self._db, today)
        status = record.status
        if approver_id is None:
            log.error("%s is on hold: no %s available", record.draft_id, record.tier.value)
        elif status is Status.NO_APPROVER:
            status = Status.NEEDS_SPECIALIST if record.specialist_review_flags else Status.READY_FOR_REVIEW
        covering_for = assigned if approver_id not in (None, assigned) else None
        return replace(record, approver_id=approver_id, covering_for=covering_for, status=status)

    def _step_for(self, record: QuoteRecord, user: Approver) -> Step:
        """Return the step this user may act on now, or refuse."""
        step = STEP_FOR_STATUS.get(record.status)
        if step is None:
            raise WorkflowError({
                Status.APPROVED: f"{record.draft_id} is already approved and locked",
                Status.STOPPED: f"{record.draft_id} was stopped because a contract price is no longer valid",
                Status.DUPLICATE: f"{record.draft_id} is a duplicate of {record.duplicate_of}",
                Status.NO_APPROVER: f"{record.draft_id} is on hold: nobody is available to approve it",
            }[record.status])
        if user.approver_id == record.prepared_by and not self._rules.preparer_can_approve:
            raise NotAllowed("the person who prepared a quote cannot approve or reject it")
        if step is Step.APPROVAL:
            allowed, expected = user.approver_id == record.approver_id, record.approver_id or "an available approver"
        else:
            allowed, expected = user.role == SPECIALIST_ROLE, "a quote specialist"
        if not allowed:
            if self._store.has_approved(record, user.approver_id):
                raise WorkflowError(f"{user.approver_id} has already approved {record.draft_id}")
            raise NotAllowed(f"{record.draft_id} is waiting for {expected}")
        return step

    def _contract_problems(self, record: QuoteRecord) -> tuple[ReviewFlag, ...]:
        """Check that every contract price used is still in the export and valid today (decision 13)."""
        today = self._clock.today()
        problems = []
        for line in record.lines:
            contracts = self._db.contracts.get((record.customer_id, line.part_number), ())
            if line.price_source == "contract" and not any(
                c.price == line.unit_price and c.is_valid_on(today) for c in contracts
            ):
                message = f"contract price {line.unit_price} is not valid on {today}"
                problems.append(ReviewFlag(CONTRACT_NOT_VALID, message, line.line))
        return tuple(problems)

    def _change(self, before: QuoteRecord, after: QuoteRecord, actor: str, action: str, details: dict) -> None:
        self._store.update(after)
        self._store.add_audit(after.draft_id, self._clock.now(), actor, action, before.status, after.status, details)


def _check_notes(record: QuoteRecord, step: Step, note: str, flag_notes: dict[str, str]) -> None:
    flag_ids = [flag.id for flag in record.specialist_review_flags] if step is Step.REVIEW else []
    unknown = [flag_id for flag_id in flag_notes if flag_id not in flag_ids]
    if unknown:
        raise NoteRequired(f"no such flag to resolve: {', '.join(unknown)}")
    missing = [flag_id for flag_id in flag_ids if not flag_notes.get(flag_id)]
    if missing:
        raise NoteRequired(f"a note is required in flag_notes for: {', '.join(missing)}")
    if record.status is Status.RETURNED and not note:
        raise NoteRequired("a note is required to resubmit a rejected quote")

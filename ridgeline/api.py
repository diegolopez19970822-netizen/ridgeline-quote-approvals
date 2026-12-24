"""HTTP API for quote approvals.

Run: python -m uvicorn --factory ridgeline.api:create_app
Docs: http://127.0.0.1:8000/docs

X-User-Id says who is acting. It is not a login: put real authentication in front before production use.
"""
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from typing import Annotated

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .approvers import check_approvers
from .clock import Clock
from .config import Settings
from .flags import ReviewFlag
from .records import QuoteRecord, Status
from .reporting_db import ReportingDb
from .rules import Rules
from .store import QuoteStore
from .workflow import Workflow, WorkflowError

UserId = Annotated[str | None, Header(alias="X-User-Id")]


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = ""
    flag_notes: dict[str, str] = {}  # flag ID -> how the specialist resolved it


class RejectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    clock = clock or Clock(settings.now, settings.timezone)
    rules = Rules.load(settings.rules_file)
    app = FastAPI(title="Ridgeline quote approvals")

    @contextmanager
    def open_workflow() -> Iterator[Workflow]:
        # Read the export on every request: it changes nightly, and so do absences and contracts.
        db = ReportingDb.load(settings.reporting_db)
        check_approvers(db)
        with QuoteStore(settings.quote_db) as store:
            yield Workflow(store, db, rules, clock)

    @app.exception_handler(WorkflowError)
    def refuse(request: Request, error: WorkflowError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=error.http_status)

    @app.get("/quotes")
    def list_quotes(user_id: UserId = None, status: Status | None = None):
        with open_workflow() as workflow:
            workflow.user(user_id)
            return {"quotes": [_summary(record) for record in workflow.list_quotes(status)]}

    @app.get("/quotes/{draft_id}")
    def view_quote(draft_id: str, user_id: UserId = None):
        with open_workflow() as workflow:
            workflow.user(user_id)
            return _full(workflow.view(draft_id))

    @app.get("/quotes/{draft_id}/audit")
    def view_audit_log(draft_id: str, user_id: UserId = None):
        with open_workflow() as workflow:
            workflow.user(user_id)
            return {"draft_id": draft_id, "entries": workflow.audit_log(draft_id)}

    @app.post("/quotes/{draft_id}/approve")
    def approve_quote(draft_id: str, body: ApproveBody | None = None, user_id: UserId = None):
        body = body or ApproveBody()
        with open_workflow() as workflow:
            record = workflow.approve(draft_id, user_id, body.note, body.flag_notes)
        if record.status is Status.STOPPED:  # saved, but not approved
            problems = [flag.message for flag in record.specialist_review_flags if flag.code == "contract_not_valid"]
            return JSONResponse(
                {"detail": f"{draft_id} was stopped: {'; '.join(problems)}", "quote": _full(record)}, status_code=409
            )
        return _full(record)

    @app.post("/quotes/{draft_id}/reject")
    def reject_quote(draft_id: str, body: RejectBody, user_id: UserId = None):
        with open_workflow() as workflow:
            return _full(workflow.reject(draft_id, user_id, body.reason))

    return app


def _summary(record: QuoteRecord) -> dict:
    """Money and percentages are strings, so no client reads them as floating point."""
    return {
        "draft_id": record.draft_id,
        "rfq_id": record.rfq_id,
        "customer_id": record.customer_id,
        "prepared_by": record.prepared_by,
        "status": record.status.value,
        "tier": record.tier.value if record.tier else None,
        "approver_id": record.approver_id,
        "covering_for": record.covering_for,
        "duplicate_of": record.duplicate_of,
        "locked": record.locked,
        "net_total": str(record.net_total),
        "effective_discount_pct": f"{record.effective_discount * 100:.4f}",
        "specialist_review_flags": [_flag(flag) for flag in record.specialist_review_flags],
        "warnings": [_flag(warning) for warning in record.warnings],
    }


def _full(record: QuoteRecord) -> dict:
    lines = [
        {**asdict(line), "list_price": str(line.list_price), "unit_price": str(line.unit_price)}
        for line in record.lines
    ]
    return {**_summary(record), "proposed_discount_pct": str(record.discount_pct), "reason": record.reason,
            "lines": lines}


def _flag(flag: ReviewFlag) -> dict:
    return {"id": flag.id, **asdict(flag)}

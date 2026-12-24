"""SQLite storage for quotes. This is our own file, separate from the read-only reporting database."""
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .clock import parse_timestamp
from .flags import ReviewFlag
from .records import QuoteLine, QuoteRecord, Status, Tier

# Money and percentages are TEXT, because SQLite would store them as floating point numbers.
SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    draft_id                TEXT PRIMARY KEY,
    rfq_id                  TEXT NOT NULL,
    lines_key               TEXT NOT NULL,
    received_at             TEXT NOT NULL,
    saved_at                TEXT NOT NULL,
    customer_id             TEXT NOT NULL,
    prepared_by             TEXT NOT NULL,
    discount_pct            TEXT NOT NULL,
    net_total               TEXT NOT NULL,
    effective_discount      TEXT NOT NULL,
    lines                   TEXT NOT NULL,
    status                  TEXT NOT NULL,
    tier                    TEXT,
    reason                  TEXT NOT NULL,
    approver_id             TEXT,
    covering_for            TEXT,
    duplicate_of            TEXT REFERENCES quotes (draft_id),
    specialist_review_flags TEXT NOT NULL,
    warnings                TEXT NOT NULL,
    locked                  INTEGER NOT NULL,
    round                   INTEGER NOT NULL,
    draft                   TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS quotes_by_content ON quotes (rfq_id, lines_key, received_at);

CREATE TABLE IF NOT EXISTS approvals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id   TEXT NOT NULL REFERENCES quotes (draft_id),
    round      INTEGER NOT NULL,
    step       TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    at         TEXT NOT NULL,
    note       TEXT NOT NULL,
    flag_notes TEXT NOT NULL,
    UNIQUE (draft_id, round, step)
) STRICT;

CREATE TABLE IF NOT EXISTS audit_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id      TEXT NOT NULL REFERENCES quotes (draft_id),
    at            TEXT NOT NULL,
    actor         TEXT NOT NULL,
    action        TEXT NOT NULL,
    status_before TEXT,
    status_after  TEXT NOT NULL,
    details       TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS audit_log_by_quote ON audit_log (draft_id, id);

-- The database itself refuses changes to history, whatever the code does.
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit entries cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit entries cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_replace BEFORE INSERT ON audit_log
WHEN EXISTS (SELECT 1 FROM audit_log WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'audit entries cannot be replaced'); END;
CREATE TRIGGER IF NOT EXISTS approvals_no_update BEFORE UPDATE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS approvals_no_delete BEFORE DELETE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS approvals_no_replace BEFORE INSERT ON approvals
WHEN EXISTS (
    SELECT 1 FROM approvals
    WHERE id = NEW.id OR (draft_id = NEW.draft_id AND round = NEW.round AND step = NEW.step)
)
BEGIN SELECT RAISE(ABORT, 'approvals cannot be replaced'); END;

CREATE TRIGGER IF NOT EXISTS quotes_locked BEFORE UPDATE OF
    draft_id, rfq_id, lines_key, customer_id, prepared_by, discount_pct, net_total, effective_discount,
    lines, tier, approver_id, draft
ON quotes WHEN OLD.locked = 1
BEGIN SELECT RAISE(ABORT, 'quote is locked'); END;
CREATE TRIGGER IF NOT EXISTS quotes_approved BEFORE UPDATE ON quotes WHEN OLD.status = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved quotes cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS quotes_no_delete BEFORE DELETE ON quotes
BEGIN SELECT RAISE(ABORT, 'quotes cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS quotes_no_replace BEFORE INSERT ON quotes
WHEN EXISTS (SELECT 1 FROM quotes WHERE draft_id = NEW.draft_id)
BEGIN SELECT RAISE(ABORT, 'quotes cannot be replaced'); END;
"""
SYSTEM = "system"  # audit actor for automatic actions
# These can change when the same draft is sent again.
DELIVERY_FIELDS = {"created_at", "note"}


class DraftConflictError(ValueError):
    """A saved draft_id arrived again with different content."""


@dataclass(frozen=True)
class Original:
    draft_id: str
    discount_pct: Decimal


class QuoteStore:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)

    def __enter__(self) -> "QuoteStore":
        return self

    def __exit__(self, *exc) -> None:
        self._db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Take the write lock first, so two runs cannot both save the same RFQ as an original."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def find_saved(self, draft: dict) -> QuoteRecord | None:
        """Return the saved result for this draft_id, if there is one."""
        row = self._db.execute("SELECT * FROM quotes WHERE draft_id = ?", (draft["draft_id"],)).fetchone()
        if row is None:
            return None
        if _content(json.loads(row["draft"])) != _content(json.loads(json.dumps(draft))):
            raise DraftConflictError(f"{draft['draft_id']} is already saved with different content")
        return _to_record(row)

    def find_original(self, draft: dict, window: timedelta) -> Original | None:
        """Find a saved quote with the same RFQ and lines, received within the window.

        It looks both ways in time, because a draft can reach us after a newer copy of itself.
        """
        received = parse_timestamp(draft["created_at"])
        row = self._db.execute(
            """
            SELECT original.draft_id, original.discount_pct
            FROM quotes AS match
            JOIN quotes AS original ON original.draft_id = COALESCE(match.duplicate_of, match.draft_id)
            WHERE match.rfq_id = ? AND match.lines_key = ? AND match.received_at BETWEEN ? AND ?
            ORDER BY match.received_at LIMIT 1
            """,
            (draft["rfq_id"], _lines_key(draft), _utc(received - window), _utc(received + window)),
        ).fetchone()
        return Original(row["draft_id"], Decimal(row["discount_pct"])) if row else None

    def save(self, draft: dict, record: QuoteRecord, now: datetime) -> None:
        values = {
            "draft_id": record.draft_id,
            "rfq_id": draft["rfq_id"],
            "lines_key": _lines_key(draft),
            "received_at": _utc(parse_timestamp(draft["created_at"])),
            "saved_at": _utc(now),
            "customer_id": record.customer_id,
            "prepared_by": record.prepared_by,
            "discount_pct": str(record.discount_pct),
            "net_total": str(record.net_total),
            "effective_discount": str(record.effective_discount),
            "lines": json.dumps([asdict(line) for line in record.lines], default=str),
            "status": record.status.value,
            "tier": record.tier.value if record.tier else None,
            "reason": record.reason,
            "approver_id": record.approver_id,
            "covering_for": record.covering_for,
            "duplicate_of": record.duplicate_of,
            "specialist_review_flags": _flags_json(record.specialist_review_flags),
            "warnings": _flags_json(record.warnings),
            "locked": int(record.locked),
            "round": record.round,
            "draft": json.dumps(draft),
        }
        names = ", ".join(values)
        marks = ", ".join(f":{name}" for name in values)
        self._db.execute(f"INSERT INTO quotes ({names}) VALUES ({marks})", values)
        details = {
            "net_total": str(record.net_total),
            "approver_id": record.approver_id,
            "reason": record.reason,
            "flags": [flag.id for flag in record.specialist_review_flags],
        }
        self.add_audit(record.draft_id, now, SYSTEM, "received", None, record.status, details)

    def get(self, draft_id: str) -> QuoteRecord | None:
        row = self._db.execute("SELECT * FROM quotes WHERE draft_id = ?", (draft_id,)).fetchone()
        return _to_record(row) if row else None

    def all(self) -> list[QuoteRecord]:
        return [_to_record(row) for row in self._db.execute("SELECT * FROM quotes ORDER BY received_at, draft_id")]

    def update(self, record: QuoteRecord) -> None:
        """Save the approval state. Prices, lines and the discount are never updated."""
        # Leave approver_id out when it has not changed: the lock refuses any write to it.
        self._db.execute(
            "UPDATE quotes SET approver_id = ?, covering_for = ? WHERE draft_id = ? AND approver_id IS NOT ?",
            (record.approver_id, record.covering_for, record.draft_id, record.approver_id),
        )
        self._db.execute(
            "UPDATE quotes SET status = ?, locked = ?, round = ?, specialist_review_flags = ? WHERE draft_id = ?",
            (record.status.value, int(record.locked), record.round,
             _flags_json(record.specialist_review_flags), record.draft_id),
        )

    def add_approval(
        self, record: QuoteRecord, step: str, user_id: str, now: datetime, note: str, flag_notes: dict[str, str]
    ) -> None:
        """Fails if this step was already approved in this round."""
        self._db.execute(
            "INSERT INTO approvals (draft_id, round, step, user_id, at, note, flag_notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (record.draft_id, record.round, step, user_id, _utc(now), note, json.dumps(flag_notes)),
        )

    def has_approved(self, record: QuoteRecord, user_id: str) -> bool:
        """True if the user has approved a step since the last rejection."""
        return self._db.execute(
            "SELECT 1 FROM approvals WHERE draft_id = ? AND round = ? AND user_id = ?",
            (record.draft_id, record.round, user_id),
        ).fetchone() is not None

    def add_audit(
        self, draft_id: str, now: datetime, actor: str, action: str,
        before: Status | None, after: Status, details: dict,
    ) -> None:
        self._db.execute(
            "INSERT INTO audit_log (draft_id, at, actor, action, status_before, status_after, details)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (draft_id, _utc(now), actor, action, before.value if before else None, after.value, json.dumps(details)),
        )

    def audit_log(self, draft_id: str) -> list[dict]:
        rows = self._db.execute("SELECT * FROM audit_log WHERE draft_id = ? ORDER BY id", (draft_id,))
        return [{**dict(row), "details": json.loads(row["details"])} for row in rows]


def _flags_json(flags: tuple[ReviewFlag, ...]) -> str:
    return json.dumps([asdict(flag) for flag in flags])


def _lines_key(draft: dict) -> str:
    """Lines match on part, quantity and unit, in any order (decision 11)."""
    return json.dumps(sorted([item["part_number"], item["quantity"], item["unit"]] for item in draft["lines"]))


def _content(draft: dict) -> dict:
    return {key: value for key, value in draft.items() if key not in DELIVERY_FIELDS}


def _utc(moment: datetime) -> str:
    """A fixed-width UTC format, so text order is time order."""
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _to_line(data: dict) -> QuoteLine:
    prices = {name: Decimal(data[name]) for name in ("list_price", "unit_price")}
    return QuoteLine(**{**data, **prices})


def _to_record(row: sqlite3.Row) -> QuoteRecord:
    return QuoteRecord(
        draft_id=row["draft_id"],
        rfq_id=row["rfq_id"],
        customer_id=row["customer_id"],
        prepared_by=row["prepared_by"],
        discount_pct=Decimal(row["discount_pct"]),
        net_total=Decimal(row["net_total"]),
        effective_discount=Decimal(row["effective_discount"]),
        lines=tuple(_to_line(line) for line in json.loads(row["lines"])),
        status=Status(row["status"]),
        tier=Tier(row["tier"]) if row["tier"] else None,
        reason=row["reason"],
        approver_id=row["approver_id"],
        covering_for=row["covering_for"],
        duplicate_of=row["duplicate_of"],
        specialist_review_flags=tuple(ReviewFlag(**f) for f in json.loads(row["specialist_review_flags"])),
        warnings=tuple(ReviewFlag(**w) for w in json.loads(row["warnings"])),
        locked=bool(row["locked"]),
        round=row["round"],
        already_saved=True,
    )

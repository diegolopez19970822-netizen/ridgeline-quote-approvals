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
from .records import QuoteRecord, Status, Tier

# Money and percentages are TEXT, because SQLite would store them as floating point numbers.
SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    draft_id                TEXT PRIMARY KEY,
    rfq_id                  TEXT NOT NULL,
    lines_key               TEXT NOT NULL,
    received_at             TEXT NOT NULL,
    saved_at                TEXT NOT NULL,
    customer_id             TEXT NOT NULL,
    discount_pct            TEXT NOT NULL,
    net_total               TEXT NOT NULL,
    effective_discount      TEXT NOT NULL,
    status                  TEXT NOT NULL,
    tier                    TEXT,
    reason                  TEXT NOT NULL,
    approver_id             TEXT,
    covering_for            TEXT,
    duplicate_of            TEXT REFERENCES quotes (draft_id),
    specialist_review_flags TEXT NOT NULL,
    warnings                TEXT NOT NULL,
    draft                   TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS quotes_by_content ON quotes (rfq_id, lines_key, received_at);
"""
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
            "discount_pct": str(record.discount_pct),
            "net_total": str(record.net_total),
            "effective_discount": str(record.effective_discount),
            "status": record.status.value,
            "tier": record.tier.value if record.tier else None,
            "reason": record.reason,
            "approver_id": record.approver_id,
            "covering_for": record.covering_for,
            "duplicate_of": record.duplicate_of,
            "specialist_review_flags": json.dumps([asdict(f) for f in record.specialist_review_flags]),
            "warnings": json.dumps([asdict(w) for w in record.warnings]),
            "draft": json.dumps(draft),
        }
        names = ", ".join(values)
        marks = ", ".join(f":{name}" for name in values)
        self._db.execute(f"INSERT INTO quotes ({names}) VALUES ({marks})", values)


def _lines_key(draft: dict) -> str:
    """Lines match on part, quantity and unit, in any order (decision 11)."""
    return json.dumps(sorted([item["part_number"], item["quantity"], item["unit"]] for item in draft["lines"]))


def _content(draft: dict) -> dict:
    return {key: value for key, value in draft.items() if key not in DELIVERY_FIELDS}


def _utc(moment: datetime) -> str:
    """A fixed-width UTC format, so text order is time order."""
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _to_record(row: sqlite3.Row) -> QuoteRecord:
    return QuoteRecord(
        draft_id=row["draft_id"],
        customer_id=row["customer_id"],
        discount_pct=Decimal(row["discount_pct"]),
        net_total=Decimal(row["net_total"]),
        effective_discount=Decimal(row["effective_discount"]),
        status=Status(row["status"]),
        tier=Tier(row["tier"]) if row["tier"] else None,
        reason=row["reason"],
        approver_id=row["approver_id"],
        covering_for=row["covering_for"],
        duplicate_of=row["duplicate_of"],
        specialist_review_flags=tuple(ReviewFlag(**f) for f in json.loads(row["specialist_review_flags"])),
        warnings=tuple(ReviewFlag(**w) for w in json.loads(row["warnings"])),
        already_saved=True,
    )

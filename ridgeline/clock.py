"""The single source of the current time, so it can be fixed for the sample data."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo


def parse_timestamp(value: str) -> datetime:
    """Parse ISO 8601 and insist on an offset, so ages are never computed from ambiguous times."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp needs a UTC offset: {value!r}")
    return parsed


class Clock:
    def __init__(self, fixed: str | None = None, business_timezone: str = "America/Chicago"):
        self._fixed = parse_timestamp(fixed) if fixed else None
        self._zone = ZoneInfo(business_timezone)

    def now(self) -> datetime:
        return (self._fixed or datetime.now(timezone.utc)).astimezone(self._zone)

    def today(self) -> date:
        """Today in the business time zone. Contract validity depends on this."""
        return self.now().date()

"""Read-only client for the stock API, with timeout, retries and exponential backoff."""
import http.client
import json
import logging
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from .clock import parse_timestamp
from .config import Settings
from .flags import STALE_STOCK, STOCK_UNAVAILABLE, ReviewFlag

log = logging.getLogger(__name__)

MAX_PARTS_PER_REQUEST = 50
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


class StockStatus(Enum):
    FOUND = "found"
    NOT_FOUND = "not_found"  # the API answered: it does not know this part
    UNAVAILABLE = "unavailable"  # the API never gave a usable answer


@dataclass(frozen=True)
class StockResult:
    part_number: str
    status: StockStatus
    warehouses: dict[str, int] | None = None
    as_of: datetime | None = None


class StockApiError(RuntimeError):
    """The API rejected the request itself, so retrying cannot help (wrong URL, bad request)."""


class _Retryable(Exception):
    def __init__(self, reason: str, retry_after: float = 0):
        super().__init__(reason)
        self.retry_after = retry_after


class StockClient:
    def __init__(self, settings: Settings, sleep: Callable[[float], None] = time.sleep):
        self._settings = settings
        self._sleep = sleep

    def get_stock(self, part_numbers: Iterable[str]) -> dict[str, StockResult]:
        """Return one result per part. An outage gives UNAVAILABLE results, not an exception."""
        parts = list(dict.fromkeys(part_numbers))
        results: dict[str, StockResult] = {}
        for start in range(0, len(parts), MAX_PARTS_PER_REQUEST):
            results.update(self._get_batch(parts[start : start + MAX_PARTS_PER_REQUEST]))
        return results

    def _get_batch(self, parts: list[str]) -> dict[str, StockResult]:
        attempts = self._settings.stock_max_attempts
        for attempt in range(1, attempts + 1):
            try:
                return self._request(parts)
            except _Retryable as error:
                log.warning("stock API attempt %d of %d failed: %s", attempt, attempts, error)
                if attempt < attempts:
                    self._sleep(self._delay(attempt, error.retry_after))
        return {part: StockResult(part, StockStatus.UNAVAILABLE) for part in parts}

    def _delay(self, attempt: int, retry_after: float) -> float:
        """Double the wait each time, respect the server's hint, add jitter, and cap the result."""
        backoff = self._settings.stock_backoff_seconds * 2 ** (attempt - 1)
        wait = max(backoff, retry_after) + random.uniform(0, backoff / 2)
        return min(wait, self._settings.stock_backoff_max_seconds)

    def _request(self, parts: list[str]) -> dict[str, StockResult]:
        query = urllib.parse.urlencode({"part_numbers": ",".join(parts)}, safe=",")
        url = f"{self._settings.stock_api_url.rstrip('/')}/v1/stock?{query}"
        try:
            with urllib.request.urlopen(url, timeout=self._settings.stock_timeout_seconds) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            with error:
                if error.code not in RETRYABLE_STATUSES:
                    raise StockApiError(f"stock API returned {error.code} for {url}") from error
                raise _Retryable(f"HTTP {error.code}", _retry_after(error)) from error
        except (OSError, http.client.HTTPException) as error:  # includes timeouts and refused connections
            raise _Retryable(f"{type(error).__name__}: {error}") from error
        try:
            return _parse(json.loads(body), parts)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise _Retryable(f"unusable response: {error!r}") from error


def _retry_after(error: urllib.error.HTTPError) -> float:
    try:
        return max(0.0, float(json.loads(error.read())["retry_after_seconds"]))
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return 0.0


def _parse(body: dict, parts: list[str]) -> dict[str, StockResult]:
    results = {part: StockResult(part, StockStatus.NOT_FOUND) for part in body["not_found"]}
    for item in body["items"]:
        results[item["part_number"]] = StockResult(
            part_number=item["part_number"],
            status=StockStatus.FOUND,
            warehouses={name: int(count) for name, count in item["warehouses"].items()},
            as_of=parse_timestamp(item["as_of"]),
        )
    missing = [part for part in parts if part not in results]
    if missing:
        raise ValueError(f"no answer for {', '.join(missing)}")
    return {part: results[part] for part in parts}


def stock_flags(
    draft_lines: list[dict], stock: dict[str, StockResult], now: datetime, max_age: timedelta
) -> tuple[ReviewFlag, ...]:
    """Flag lines whose stock could not be read, or was read too long ago."""
    flags = []
    for item in draft_lines:
        result = stock[item["part_number"]]
        if result.status is StockStatus.UNAVAILABLE:
            flags.append(ReviewFlag(STOCK_UNAVAILABLE, "stock unavailable after retries", item["line"]))
        elif result.as_of is not None and now - result.as_of > max_age:
            flags.append(
                ReviewFlag(STALE_STOCK, f"stock reading is stale (taken {result.as_of.isoformat()})", item["line"])
            )
    return tuple(flags)

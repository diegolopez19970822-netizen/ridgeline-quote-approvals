"""Settings, read from environment variables.

RIDGELINE_NOW                  fixed current time, ISO 8601 with offset (default: real time)
RIDGELINE_TIMEZONE             time zone that decides what "today" is (default: America/Chicago)
RIDGELINE_REPORTING_DB         folder with the nightly export (default: reporting_db)
STOCK_API_URL                  default: http://127.0.0.1:8080
STOCK_TIMEOUT_SECONDS          per attempt (default: 2)
STOCK_MAX_ATTEMPTS             first try plus retries (default: 4)
STOCK_BACKOFF_SECONDS          wait before the first retry, doubled each time (default: 0.5)
STOCK_BACKOFF_MAX_SECONDS      longest wait between attempts (default: 8)
STOCK_MAX_AGE_HOURS            older stock readings are stale (default: 24)
EXPORT_MAX_AGE_HOURS           older reporting exports are stale (default: 36)
"""
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    now: str | None = None
    timezone: str = "America/Chicago"
    reporting_db: Path = PROJECT_ROOT / "reporting_db"
    # 127.0.0.1, not localhost: Windows tries IPv6 first, which is slow against an IPv4 server.
    stock_api_url: str = "http://127.0.0.1:8080"
    stock_timeout_seconds: float = 2.0
    stock_max_attempts: int = 4
    stock_backoff_seconds: float = 0.5
    stock_backoff_max_seconds: float = 8.0
    stock_max_age: timedelta = timedelta(hours=24)
    export_max_age: timedelta = timedelta(hours=36)

    def __post_init__(self):
        if self.stock_max_attempts < 1:
            raise ValueError("STOCK_MAX_ATTEMPTS must be at least 1")
        if self.stock_timeout_seconds <= 0:
            raise ValueError("STOCK_TIMEOUT_SECONDS must be greater than 0")

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        readers = {
            "now": ("RIDGELINE_NOW", str),
            "timezone": ("RIDGELINE_TIMEZONE", str),
            "reporting_db": ("RIDGELINE_REPORTING_DB", Path),
            "stock_api_url": ("STOCK_API_URL", str),
            "stock_timeout_seconds": ("STOCK_TIMEOUT_SECONDS", float),
            "stock_max_attempts": ("STOCK_MAX_ATTEMPTS", int),
            "stock_backoff_seconds": ("STOCK_BACKOFF_SECONDS", float),
            "stock_backoff_max_seconds": ("STOCK_BACKOFF_MAX_SECONDS", float),
            "stock_max_age": ("STOCK_MAX_AGE_HOURS", lambda v: timedelta(hours=float(v))),
            "export_max_age": ("EXPORT_MAX_AGE_HOURS", lambda v: timedelta(hours=float(v))),
        }
        return cls(**{field: read(env[name]) for field, (name, read) in readers.items() if env.get(name)})

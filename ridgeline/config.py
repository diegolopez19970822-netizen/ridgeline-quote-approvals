"""Technical settings, read from environment variables. Approval rules are in approval_config.toml.

RIDGELINE_NOW                  fixed current time, ISO 8601 with offset (default: real time)
RIDGELINE_TIMEZONE             time zone that decides what "today" is (default: America/Chicago)
RIDGELINE_REPORTING_DB         folder with the nightly export (default: reporting_db)
RIDGELINE_DB                   SQLite file where quotes are saved (default: data/quotes.db)
RIDGELINE_RULES                approval rules file (default: approval_config.toml)
STOCK_API_URL                  default: http://127.0.0.1:8080
STOCK_TIMEOUT_SECONDS          per attempt (default: 2)
STOCK_MAX_ATTEMPTS             first try plus retries (default: 4)
STOCK_BACKOFF_SECONDS          wait before the first retry, doubled each time (default: 0.5)
STOCK_BACKOFF_MAX_SECONDS      longest wait between attempts (default: 8)
"""
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
POLICY_NOW = "2026-10-12T09:30:00-05:00"  # the time approval_rules.md says to assume for the sample drafts


@dataclass(frozen=True)
class Settings:
    now: str | None = None
    timezone: str = "America/Chicago"
    reporting_db: Path = PROJECT_ROOT / "reporting_db"
    quote_db: Path = PROJECT_ROOT / "data" / "quotes.db"
    rules_file: Path = PROJECT_ROOT / "approval_config.toml"
    # 127.0.0.1, not localhost: Windows tries IPv6 first, which is slow against an IPv4 server.
    stock_api_url: str = "http://127.0.0.1:8080"
    stock_timeout_seconds: float = 2.0
    stock_max_attempts: int = 4
    stock_backoff_seconds: float = 0.5
    stock_backoff_max_seconds: float = 8.0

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
            "quote_db": ("RIDGELINE_DB", Path),
            "rules_file": ("RIDGELINE_RULES", Path),
            "stock_api_url": ("STOCK_API_URL", str),
            "stock_timeout_seconds": ("STOCK_TIMEOUT_SECONDS", float),
            "stock_max_attempts": ("STOCK_MAX_ATTEMPTS", int),
            "stock_backoff_seconds": ("STOCK_BACKOFF_SECONDS", float),
            "stock_backoff_max_seconds": ("STOCK_BACKOFF_MAX_SECONDS", float),
        }
        return cls(**{field: read(env[name]) for field, (name, read) in readers.items() if env.get(name)})

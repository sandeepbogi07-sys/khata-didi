"""Application configuration loaded from environment variables and optional .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30), name="IST")

_PLACEHOLDER_MARKERS = ("replace-with-",)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def now_ist() -> datetime:
    """Return the current datetime in India Standard Time (UTC+5:30)."""
    return datetime.now(IST)


def today_ist() -> date:
    """Return today's date in India Standard Time (UTC+5:30)."""
    return now_ist().date()


def load_dotenv(env_path: Path | None = None) -> dict[str, str]:
    """Load KEY=VALUE entries from a .env file into os.environ without overriding existing vars."""
    path = env_path if env_path is not None else _PROJECT_ROOT / ".env"
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        loaded[key] = value
        if key not in os.environ:
            os.environ[key] = value
    return loaded


def is_missing_or_placeholder(value: str | None) -> bool:
    """Return True if a config value is empty or still uses an .env.example placeholder."""
    if value is None:
        return True
    cleaned = value.strip()
    if not cleaned:
        return True
    return any(cleaned.lower().startswith(marker) for marker in _PLACEHOLDER_MARKERS)


def resolve_sqlite_path(database_url: str) -> str:
    """Convert a sqlite:/// URL into a filesystem path (or ':memory:')."""
    prefix = "sqlite:///"
    if database_url == "sqlite:///:memory:":
        return ":memory:"
    if database_url.startswith(prefix):
        return database_url[len(prefix) :]
    if "://" in database_url:
        raise ValueError(f"Only sqlite:/// URLs are supported, got: {database_url!r}")
    return database_url


@dataclass(frozen=True)
class Settings:
    database_url: str
    llm_base_url: str | None
    llm_model: str | None
    llm_api_key: str | None


def load_settings(env_path: Path | None = None) -> Settings:
    """Load settings from .env (if present) and the current process environment."""
    load_dotenv(env_path)
    return Settings(
        database_url=os.environ.get("DATABASE_URL", "sqlite:///./khata_didi.db"),
        llm_base_url=os.environ.get("LLM_BASE_URL"),
        llm_model=os.environ.get("LLM_MODEL"),
        llm_api_key=os.environ.get("LLM_API_KEY"),
    )

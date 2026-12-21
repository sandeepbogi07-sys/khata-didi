"""Shared internal helpers for Member B modules (validation, DB reads, safe filenames)."""

from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any

from app.config import load_settings, resolve_sqlite_path
from app.ledger.db import connect, init_db
from app.ledger.models import LedgerEntry, paise_to_inr

FORBIDDEN_PII_KEYS = frozenset(
    {
        "aadhaar",
        "aadhar",
        "aadhaar_number",
        "aadhar_number",
        "pan",
        "pan_number",
        "pan_card",
    }
)

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "generated"


def validate_user_id(user_id: str) -> str:
    """Validate and trim user_id; reject empty or non-string values."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")
    return user_id.strip()


def reject_forbidden_pii(profile: dict[str, Any] | None) -> None:
    """Reject Aadhaar/PAN fields (including nested dicts) so they are never collected."""
    if not profile:
        return
    if not isinstance(profile, dict):
        raise ValueError("profile must be a dict if provided")

    found: set[str] = set()

    def _scan(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                norm = str(key).strip().lower()
                if norm in FORBIDDEN_PII_KEYS:
                    found.add(str(key))
                _scan(value)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                _scan(item)

    _scan(profile)
    if found:
        raise ValueError(f"Refusing sensitive ID field(s): {', '.join(sorted(found))}")


def resolve_db_path(db_path: str | Path | None) -> str | Path:
    """Resolve explicit db_path or fall back to configured DATABASE_URL."""
    if db_path is not None:
        return db_path
    settings = load_settings()
    return resolve_sqlite_path(settings.database_url)


def safe_file_stem(user_id: str) -> str:
    """Return a deterministic, PII-safe filename stem scoped to user_id."""
    cleaned = validate_user_id(user_id)
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", cleaned).strip("_")[:16]
    if slug:
        return f"{slug}_{digest}"
    return f"u_{digest}"


def fetch_user_entries(
    db_path: str | Path,
    user_id: str,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[LedgerEntry]:
    """Fetch confirmed ledger entries filtered strictly by user_id and optional IST date range."""
    cleaned_user_id = validate_user_id(user_id)
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError("start_date cannot be after end_date")

    init_db(db_path)
    clauses = ["user_id = ?"]
    params: list[Any] = [cleaned_user_id]
    if start_date is not None:
        clauses.append("entry_date >= ?")
        params.append(start_date.isoformat())
    if end_date is not None:
        clauses.append("entry_date <= ?")
        params.append(end_date.isoformat())

    sql = (
        "SELECT user_id, entry_date, type, item, quantity, amount_paise "
        f"FROM ledger_entries WHERE {' AND '.join(clauses)} "
        "ORDER BY entry_date ASC, id ASC"
    )
    with connect(db_path) as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()

    return [
        LedgerEntry(
            user_id=row["user_id"],
            date=date.fromisoformat(row["entry_date"]),
            type=row["type"],
            item=row["item"],
            quantity=row["quantity"],
            amount_inr=paise_to_inr(row["amount_paise"]),
        )
        for row in rows
    ]

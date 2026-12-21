"""Deterministic business summary calculations (Phase 2 placeholder)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any


def _validate_user_id(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")
    return user_id.strip()


def get_summary(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict[str, Any]:
    """Return Python-calculated business summary for user_id.

    See docs/interfaces.md for the full input/output/error contract.
    """
    _validate_user_id(user_id)
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError("start_date cannot be after end_date")
    raise NotImplementedError("get_summary is scheduled for Phase 2.")

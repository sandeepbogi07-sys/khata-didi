"""Weekly Hindi data-backed insight generator (Phase 6 placeholder)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any


def _validate_user_id(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")
    return user_id.strip()


def weekly_insight(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Return one short Hindi insight calculated from user_id's own data.

    See docs/interfaces.md for the full input/output/error contract.
    """
    _validate_user_id(user_id)
    raise NotImplementedError("weekly_insight is scheduled for Phase 6.")

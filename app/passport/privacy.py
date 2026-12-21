"""Per-user data deletion across ledger, drafts, consents, and files (Phase 7 placeholder)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _validate_user_id(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")
    return user_id.strip()


def delete_user_data(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Delete ledger entries, drafts, consent records, and generated files for user_id.

    See docs/interfaces.md for the full input/output/error contract.
    """
    _validate_user_id(user_id)
    raise NotImplementedError("delete_user_data is scheduled for Phase 7.")

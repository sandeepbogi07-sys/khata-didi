"""Government scheme & registration retrieval and rule matching (Phase 4 placeholder)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

_FORBIDDEN_PII_KEYS = frozenset({"aadhaar", "aadhar", "aadhaar_number", "pan", "pan_number"})


def _validate_user_id(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")
    return user_id.strip()


def _reject_forbidden_pii(profile: dict[str, Any] | None) -> None:
    if not profile:
        return
    found = sorted(k for k in profile if str(k).strip().lower() in _FORBIDDEN_PII_KEYS)
    if found:
        raise ValueError(f"Refusing sensitive ID field(s): {', '.join(found)}")


def match_schemes(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Match user_id against documented government schemes and registrations.

    See docs/interfaces.md for the full input/output/error contract.
    """
    _validate_user_id(user_id)
    _reject_forbidden_pii(profile)
    raise NotImplementedError("match_schemes is scheduled for Phase 4.")

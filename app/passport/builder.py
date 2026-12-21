"""One-page Hindi Business Passport PDF builder (Phase 3 placeholder)."""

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


def build_passport(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    business_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a one-page Business Passport PDF for user_id.

    See docs/interfaces.md for the full input/output/error contract.
    """
    _validate_user_id(user_id)
    _reject_forbidden_pii(business_profile)
    raise NotImplementedError("build_passport is scheduled for Phase 3.")

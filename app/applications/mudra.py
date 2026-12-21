"""Draft Mudra loan application builder (Phase 5 placeholder)."""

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


def draft_loan(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    profile: dict[str, Any] | None = None,
    requested_amount_inr: int | float | None = None,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build a draft PMMY Mudra loan application from ledger figures for user_id.

    See docs/interfaces.md for the full input/output/error contract.
    """
    _validate_user_id(user_id)
    _reject_forbidden_pii(profile)
    if requested_amount_inr is not None:
        if isinstance(requested_amount_inr, bool) or requested_amount_inr <= 0:
            raise ValueError("requested_amount_inr must be a positive number")
    raise NotImplementedError("draft_loan is scheduled for Phase 5.")

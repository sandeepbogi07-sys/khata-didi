"""Contract tests for Member B public interfaces."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.applications import draft_loan
from app.passport import (
    build_passport,
    delete_user_data,
    get_summary,
    weekly_insight,
)
from app.schemes import match_schemes

ALL_INTERFACES = [
    get_summary,
    build_passport,
    match_schemes,
    draft_loan,
    weekly_insight,
    delete_user_data,
]


@pytest.mark.parametrize("func", ALL_INTERFACES)
@pytest.mark.parametrize("bad_user_id", ["", "   ", "\t\n"])
def test_interfaces_reject_blank_user_id(func, bad_user_id: str) -> None:
    with pytest.raises(ValueError, match="user_id"):
        func(bad_user_id)


def test_get_summary_rejects_inverted_date_range() -> None:
    with pytest.raises(ValueError, match="start_date"):
        get_summary("user-123", start_date=date(2026, 12, 21), end_date=date(2026, 12, 1))


@pytest.mark.parametrize(
    "func,kwarg",
    [
        (build_passport, "business_profile"),
        (match_schemes, "profile"),
        (draft_loan, "profile"),
    ],
)
@pytest.mark.parametrize("pii_key", ["aadhaar", "AADHAAR_NUMBER", "pan", "pan_number"])
def test_interfaces_refuse_aadhaar_and_pan(func, kwarg: str, pii_key: str) -> None:
    with pytest.raises(ValueError, match="Refusing sensitive ID field"):
        func("user-123", **{kwarg: {pii_key: "REDACTED"}})


def test_interfaces_refuse_nested_aadhaar_and_pan() -> None:
    with pytest.raises(ValueError, match="Refusing sensitive ID field"):
        match_schemes("user-123", profile={"owner": {"pan_card": "REDACTED"}})


def test_draft_loan_rejects_non_positive_amount() -> None:
    with pytest.raises(ValueError, match="requested_amount_inr"):
        draft_loan("user-123", requested_amount_inr=0)
    with pytest.raises(ValueError, match="requested_amount_inr"):
        draft_loan("user-123", requested_amount_inr=-5000)


def test_docs_interfaces_documents_all_six_functions() -> None:
    doc = Path("docs/interfaces.md").read_text(encoding="utf-8")
    for name in (
        "get_summary",
        "build_passport",
        "match_schemes",
        "draft_loan",
        "weekly_insight",
        "delete_user_data",
    ):
        assert f"`{name}`" in doc

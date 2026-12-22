"""Tests for Phase 4 (schemes & registrations) and Phase 5 (Mudra draft)."""

from __future__ import annotations

from pathlib import Path

from app.applications.mudra import draft_loan
from app.passport.synthetic_loader import (
    SYNTHETIC_USER_ID,
    load_synthetic_tiffin_data,
)
from app.schemes.matcher import match_schemes
from app.schemes.retriever import load_scheme_documents, retrieve_scheme_info


def test_all_four_official_scheme_docs_load_with_citations() -> None:
    docs = load_scheme_documents()
    assert set(docs) == {
        "pmmy_mudra",
        "udyam_msme",
        "fssai_registration",
        "gst_registration",
    }
    for doc in docs.values():
        assert doc.official_source_url.startswith("https://")
        assert doc.date_checked == "2026-12-21"


def test_retrieve_scheme_info_returns_cited_results() -> None:
    hits = retrieve_scheme_info("tiffin fssai food registration")
    assert hits
    assert hits[0]["scheme_id"] == "fssai_registration"
    assert hits[0]["official_source_url"] == "https://foscos.fssai.gov.in"
    assert hits[0]["date_checked"] == "2026-12-21"


def test_match_schemes_asks_for_missing_business_type(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    load_synthetic_tiffin_data(db_path)

    result = match_schemes(SYNTHETIC_USER_ID, db_path=db_path, profile={})
    assert result["self_reported"] is True
    assert "may be eligible" in result["disclaimer"].lower()
    assert "never guaranteed" in result["disclaimer"].lower()
    assert any("business" in q.lower() for q in result["questions_for_user"])

    by_id = {m["scheme_id"]: m for m in result["matches"]}
    assert by_id["fssai_registration"]["status"] == "needs_more_info"
    assert by_id["pmmy_mudra"]["status"] == "needs_more_info"
    assert by_id["gst_registration"]["status"] == "needs_more_info"


def test_match_schemes_for_tiffin_business_uses_current_rules(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    load_synthetic_tiffin_data(db_path)

    result = match_schemes(
        SYNTHETIC_USER_ID,
        db_path=db_path,
        profile={
            "business_type": "Home Tiffin Service",
            "state": "Madhya Pradesh",
            "requested_loan_inr": 45_000,
        },
    )
    by_id = {m["scheme_id"]: m for m in result["matches"]}

    # Mudra Shishu: may_be_eligible (never guaranteed/approved)
    assert by_id["pmmy_mudra"]["status"] == "may_be_eligible"
    assert "Shishu" in by_id["pmmy_mudra"]["reason"]
    assert "may be eligible" in by_id["pmmy_mudra"]["reason"].lower()

    # FSSAI revised April 1, 2026 rule: <= 1.5 crore -> Basic Registration (Form A)
    assert by_id["fssai_registration"]["status"] == "may_be_eligible"
    assert "1.5 crore" in by_id["fssai_registration"]["reason"]
    assert "Form A" in by_id["fssai_registration"]["reason"]

    # Udyam free micro registration
    assert by_id["udyam_msme"]["status"] == "may_be_eligible"
    assert "Micro" in by_id["udyam_msme"]["reason"]

    # GST: ~₹6.4L annualized < ₹20L threshold for services in Madhya Pradesh
    assert by_id["gst_registration"]["status"] == "not_eligible"
    assert "2,000,000" in by_id["gst_registration"]["reason"]


def test_draft_loan_fills_ledger_leaves_unknowns_blank_and_writes_file(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    out_dir = tmp_path / "drafts"
    load_synthetic_tiffin_data(db_path)

    draft = draft_loan(
        SYNTHETIC_USER_ID,
        db_path=db_path,
        profile={"business_type": "Tiffin Service"},
        requested_amount_inr=120_000,
        output_dir=out_dir,
    )
    assert draft["category"] == "Kishore"
    assert draft["fields"]["reported_sales_inr"] == 74095
    assert draft["fields"]["reported_expenses_inr"] == 29155
    assert draft["fields"]["reported_net_inr"] == 44940
    assert draft["fields"]["applicant_name"] is None
    assert "applicant_name" in draft["missing_fields"]
    # Kishore includes extra financial documents list
    assert any("balance sheet" in doc.lower() for doc in draft["required_documents"])
    assert "self-reported" in draft["disclaimer"].lower()

    md_path = Path(draft["output_path"])
    assert md_path.is_file()
    content = md_path.read_text(encoding="utf-8")
    assert "DRAFT" in content
    assert "74095" in content
    assert "does not collect or store Aadhaar or PAN" in content


def test_draft_loan_tarun_plus_note(tmp_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    draft = draft_loan("u1", db_path=db_path, requested_amount_inr=1_500_000)
    assert draft["category"] == "Tarun Plus"
    assert "repaid" in (draft["category_note"] or "").lower()

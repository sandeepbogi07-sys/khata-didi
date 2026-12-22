"""Tests for Phase 3: one-page Hindi Business Passport PDF."""

from __future__ import annotations

from pathlib import Path

from app.passport.builder import build_passport, render_passport_html
from app.passport.summary import get_summary
from app.passport.synthetic_loader import (
    SYNTHETIC_USER_ID,
    load_synthetic_tiffin_data,
)


def test_passport_html_contains_hindi_disclaimer_period_and_days(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    load_synthetic_tiffin_data(db_path)
    summary = get_summary(SYNTHETIC_USER_ID, db_path=db_path)

    rendered = render_passport_html(
        summary,
        business_profile={"business_name": "सैंपल टिफ़िन सेवा", "business_type": "Tiffin"},
    )
    assert "खाता दीदी — व्यवसाय पासपोर्ट" in rendered
    assert "स्व-घोषित रिकॉर्ड" in rendered
    assert "Self-reported records, not independently verified." in rendered
    assert "2026-11-09" in rendered
    assert "2026-12-19" in rendered
    assert "34 दिन" in rendered
    assert "सैंपल टिफ़िन सेवा" in rendered


def test_build_passport_generates_one_page_pdf(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    out_dir = tmp_path / "generated"
    load_synthetic_tiffin_data(db_path)

    result = build_passport(
        SYNTHETIC_USER_ID,
        db_path=db_path,
        output_dir=out_dir,
        business_profile={
            "business_name": "लक्ष्मी टिफ़िन (सिंथेटिक)",
            "business_type": "Home Tiffin Service",
            "city_or_district": "Indore",
        },
    )

    pdf_path = Path(result["pdf_path"])
    assert pdf_path.is_file()
    assert pdf_path.stat().st_size > 10_000
    assert pdf_path.read_bytes().startswith(b"%PDF-")
    assert result["page_count"] == 1
    assert result["period_start"] == "2026-11-09"
    assert result["period_end"] == "2026-12-19"
    assert result["days_recorded"] == 34
    assert "not independently verified" in result["disclaimer"].lower()

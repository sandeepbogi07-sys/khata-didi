"""Tests for Phase 6 (weekly Hindi insight) and Phase 7 (delete_user_data)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from app.applications.mudra import draft_loan
from app.ledger.db import connect, save_entries, upsert_draft
from app.ledger.models import LedgerEntry
from app.passport.builder import build_passport
from app.passport.insights import weekly_insight
from app.passport.privacy import delete_user_data
from app.passport.summary import get_summary
from app.passport.synthetic_loader import (
    SYNTHETIC_USER_ID,
    load_synthetic_tiffin_data,
)


def test_weekly_insight_returns_no_advice_when_insufficient_data(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    save_entries(
        db_path,
        "new-didi",
        [
            LedgerEntry(
                user_id="new-didi",
                date=date(2026, 12, 20),
                type="sale",
                item="Tiffin",
                quantity=2,
                amount_inr=Decimal("160"),
            )
        ],
    )
    insight = weekly_insight("new-didi", db_path=db_path, reference_date=date(2026, 12, 21))
    assert insight["has_insight"] is False
    assert insight["language"] == "hi"
    assert insight["metric_basis"] is None
    assert insight["days_recorded"] == 1
    assert "कम से कम 3 दिन" in insight["message_hi"]


def test_weekly_insight_uses_user_data_in_hindi(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    load_synthetic_tiffin_data(db_path)

    insight = weekly_insight(
        SYNTHETIC_USER_ID,
        db_path=db_path,
        reference_date=date(2026, 12, 20),
    )
    assert insight["has_insight"] is True
    assert insight["language"] == "hi"
    assert insight["days_recorded"] == 6
    assert insight["metric_basis"] is not None
    assert "Lunch Tiffin" in insight["message_hi"]
    assert "₹" in insight["message_hi"]
    assert "self-reported" in insight["disclaimer"].lower()


def test_delete_user_data_removes_all_user_records_and_files_only(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    out_dir = tmp_path / "generated"
    load_synthetic_tiffin_data(db_path)

    other_user = "keep-this-user"
    save_entries(
        db_path,
        other_user,
        [
            LedgerEntry(
                user_id=other_user,
                date=date(2026, 12, 18),
                type="sale",
                item="Blouse",
                quantity=1,
                amount_inr=Decimal("500"),
            )
        ],
    )
    # Create drafts for both users.
    upsert_draft(db_path, SYNTHETIC_USER_ID, "awaiting_confirmation", [])
    upsert_draft(db_path, other_user, "awaiting_confirmation", [])

    # Simulate Member A's user_consents table.
    with connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_consents (
                user_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                consent_version TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO user_consents VALUES (?, ?, ?, ?)",
            (SYNTHETIC_USER_ID, "granted", "v1", "2026-12-01T10:00:00+05:30"),
        )
        conn.execute(
            "INSERT INTO user_consents VALUES (?, ?, ?, ?)",
            (other_user, "granted", "v1", "2026-12-01T10:00:00+05:30"),
        )

    # Generate PDF and Mudra draft for target user + Mudra draft for other user.
    passport_res = build_passport(SYNTHETIC_USER_ID, db_path=db_path, output_dir=out_dir)
    draft_target = draft_loan(SYNTHETIC_USER_ID, db_path=db_path, output_dir=out_dir)
    draft_other = draft_loan(other_user, db_path=db_path, output_dir=out_dir)

    result = delete_user_data(SYNTHETIC_USER_ID, db_path=db_path, output_dir=out_dir)
    assert result["deleted_ledger_entries"] == 145
    assert result["deleted_drafts"] == 1
    assert result["deleted_consents"] == 1
    assert len(result["deleted_files"]) == 2
    assert "user_consents" in result["tables_checked"]
    assert not Path(passport_res["pdf_path"]).exists()
    assert not Path(draft_target["output_path"]).exists()

    # Other user's data and draft file remain untouched!
    assert get_summary(other_user, db_path=db_path)["entry_count"] == 1
    assert Path(draft_other["output_path"]).is_file()
    with connect(db_path) as conn:
        remaining_consents = conn.execute(
            "SELECT user_id FROM user_consents"
        ).fetchall()
        assert [row[0] for row in remaining_consents] == [other_user]
        remaining_drafts = conn.execute(
            "SELECT user_id FROM pending_drafts"
        ).fetchall()
        assert [row[0] for row in remaining_drafts] == [other_user]


def test_delete_user_data_handles_missing_consents_table(tmp_path: Path) -> None:
    db_path = tmp_path / "no_consents.db"
    load_synthetic_tiffin_data(db_path)

    result = delete_user_data(SYNTHETIC_USER_ID, db_path=db_path, output_dir=tmp_path / "empty_out")
    assert result["deleted_ledger_entries"] == 145
    assert result["deleted_consents"] == 0
    assert "user_consents" in result["tables_not_present"]
    assert "processed_whatsapp_messages" in result["note"]

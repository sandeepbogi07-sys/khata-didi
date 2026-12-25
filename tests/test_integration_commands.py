from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import patch

from app.channels.processor import process_webhook_payload
from app.channels.security import hash_sender_id
from app.channels.whatsapp_client import DownloadedMedia
from app.extraction.consent import get_consent, grant_consent, has_consent
from app.extraction.conversation import handle_message
from app.ledger.db import get_draft, init_db, list_entries_for_date, save_entries, upsert_draft
from app.ledger.models import LedgerEntry
from app.speech.transcriber import TranscriptionResult


class FailIfCalledLLM:
    def complete_json(self, system_prompt: str, user_message: str) -> str:
        raise AssertionError("LLM should NOT be called for deterministic Member B commands")


def _seed_user(db_path: Path, user_id: str, day: date) -> None:
    grant_consent(db_path, user_id)
    save_entries(
        db_path,
        user_id,
        [
            LedgerEntry(user_id=user_id, date=day, type="sale", item="tiffin", quantity=12, amount_inr=800),
            LedgerEntry(user_id=user_id, date=day, type="expense", item="sabzi", amount_inr=300),
        ],
    )


def test_summary_schemes_and_loan_commands_call_member_b_without_llm(tmp_path: Path) -> None:
    db_path = tmp_path / "integration.db"
    out_dir = tmp_path / "gen"
    init_db(db_path)
    day = date(2026, 12, 22)
    _seed_user(db_path, "didi-1", day)
    llm = FailIfCalledLLM()

    r_sum = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-1",
        message="summary",
        reference_date=day,
        output_dir=out_dir,
    )
    assert r_sum.status == "command_result"
    assert "800" in r_sum.reply
    assert "300" in r_sum.reply
    assert "500" in r_sum.reply
    assert "self-reported" in r_sum.reply.lower()

    r_sch = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-1",
        message="scheme",
        reference_date=day,
        output_dir=out_dir,
    )
    assert r_sch.status == "command_result"
    assert "http" in r_sch.reply.lower()
    assert "guaranteed" in r_sch.reply.lower()

    r_loan = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-1",
        message="mudra",
        reference_date=day,
        output_dir=out_dir,
    )
    assert r_loan.status == "command_result"
    assert "mudra" in r_loan.reply.lower()
    assert "800" in r_loan.reply
    assert "draft" in r_loan.reply.lower()


def test_passport_command_uploads_and_sends_pdf_on_whatsapp(tmp_path: Path) -> None:
    db_path = tmp_path / "wa_pdf.db"
    out_dir = tmp_path / "gen"
    out_dir.mkdir(parents=True)
    fake_pdf = out_dir / "business_passport_fake.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4 fake passport")

    init_db(db_path)
    hmac_secret = "hmac-sec"
    phone = "919876543210"
    hashed_id = hash_sender_id(phone, hmac_secret)
    _seed_user(db_path, hashed_id, date(2026, 12, 22))

    sent_docs: list[tuple[str, str, str]] = []
    sent_texts: list[str] = []

    class RecordingWA:
        def send_text(self, to_phone: str, body: str) -> None:
            sent_texts.append(body)

        def download_media(self, media_id: str) -> DownloadedMedia:
            raise AssertionError("not used")

        def upload_media(self, data: bytes, *, mime_type: str, filename: str) -> str:
            assert mime_type == "application/pdf"
            assert data == b"%PDF-1.4 fake passport"
            return "media-pdf-1"

        def send_audio(self, to_phone: str, media_id: str, *, is_voice: bool = True) -> None:
            raise AssertionError("not used")

        def send_document(
            self, to_phone: str, media_id: str, *, filename: str, caption: str | None = None
        ) -> None:
            sent_docs.append((to_phone, media_id, filename))

    class UnusedSTT:
        def transcribe_file(self, audio_path: Path, *, mime_type: str | None = None) -> TranscriptionResult:
            raise AssertionError("not used")

        def transcribe_bytes(self, audio_bytes: bytes, *, filename: str = "audio.ogg", mime_type: str | None = None) -> TranscriptionResult:
            raise AssertionError("not used")

    payload = {
        "entry": [{"changes": [{"value": {"messages": [{"from": phone, "id": "w.pdf1", "type": "text", "text": {"body": "passport"}}]}}]}]
    }
    with patch(
        "app.extraction.commands.build_passport",
        return_value={
            "pdf_path": str(fake_pdf),
            "period_start": "2026-12-22",
            "period_end": "2026-12-22",
            "days_recorded": 1,
            "disclaimer": "Self-reported records, not independently verified.",
        },
    ):
        process_webhook_payload(
            payload,
            db_path=db_path,
            hmac_secret=hmac_secret,
            wa_client=RecordingWA(),
            stt_provider=UnusedSTT(),
            llm_client=FailIfCalledLLM(),
            output_dir=out_dir,
        )

    assert len(sent_texts) == 1
    assert "passport" in sent_texts[0].lower()
    assert sent_docs == [(phone, "media-pdf-1", "business_passport_fake.pdf")]


def test_delete_my_data_requires_confirmation_works_after_band_karo_and_is_user_scoped(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "delete_flow.db"
    out_dir = tmp_path / "gen"
    out_dir.mkdir(parents=True)
    init_db(db_path)
    day = date(2026, 12, 22)
    llm = FailIfCalledLLM()

    _seed_user(db_path, "didi-1", day)
    _seed_user(db_path, "didi-2", day)
    upsert_draft(
        db_path,
        "didi-1",
        "awaiting_confirmation",
        [LedgerEntry(user_id="didi-1", date=day, type="sale", item="chai", amount_inr=50)],
    )

    # Step 1: Request delete, then cancel with "nahi" — nothing deleted.
    r_ask = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-1",
        message="delete my data",
        reference_date=day,
        output_dir=out_dir,
    )
    assert r_ask.status == "delete_confirmation_required"
    assert len(list_entries_for_date(db_path, "didi-1", day)) == 2

    r_cancel = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-1",
        message="nahi",
        reference_date=day,
        output_dir=out_dir,
    )
    assert r_cancel.status == "cancelled"
    assert len(list_entries_for_date(db_path, "didi-1", day)) == 2

    # Withdraw consent first ("band karo") — delete must STILL work afterwards.
    r_withdraw = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-1",
        message="band karo",
        reference_date=day,
        output_dir=out_dir,
    )
    assert r_withdraw.status == "consent_withdrawn"
    assert get_draft(db_path, "didi-1") is None

    # Create a fresh draft-less request to delete after consent withdrawn.
    r_ask2 = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-1",
        message="mera data delete karo",
        reference_date=day,
        output_dir=out_dir,
    )
    assert r_ask2.status == "delete_confirmation_required"

    r_del = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-1",
        message="haan delete",
        reference_date=day,
        output_dir=out_dir,
    )
    assert r_del.status == "data_deleted"
    assert list_entries_for_date(db_path, "didi-1", day) == []
    assert get_consent(db_path, "didi-1") is None
    # User 2 must be completely untouched.
    assert len(list_entries_for_date(db_path, "didi-2", day)) == 2
    assert has_consent(db_path, "didi-2") is True

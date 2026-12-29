from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from app.channels.telegram import (
    BotAPITelegramClient,
    TelegramConfigurationError,
    TelegramDownloadedFile,
    create_telegram_client_from_env,
    hash_telegram_user_id,
    process_telegram_update,
)
from app.extraction.consent import CONSENT_PROMPT_HI, get_consent, grant_consent
from app.ledger.db import init_db, list_entries_for_date
from app.speech.synthesizer import SynthesisResult
from app.speech.transcriber import AUDIO_TOO_LONG_MESSAGE_HI, TranscriptionResult

HMAC_SECRET = "test-hmac-secret"
CHAT_ID = 123456789


class RecordingTelegram:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.docs: list[tuple[str, bytes]] = []
        self.voices: list[tuple[str, bytes]] = []
        self.downloads: list[str] = []

    def get_updates(self, *, offset: int | None = None, timeout: int = 25) -> list[dict]:
        return []

    def send_text(self, chat_id: int | str, text: str) -> None:
        assert chat_id == CHAT_ID
        self.texts.append(text)

    def download_file(self, file_id: str) -> TelegramDownloadedFile:
        self.downloads.append(file_id)
        return TelegramDownloadedFile(data=b"OggS-tg-voice", file_path="voice/file_1.oga")

    def send_document(
        self, chat_id: int | str, data: bytes, *, filename: str, caption: str | None = None
    ) -> None:
        self.docs.append((filename, data))

    def send_voice(
        self, chat_id: int | str, data: bytes, *, filename: str = "reply.ogg"
    ) -> None:
        self.voices.append((filename, data))


class FakeSTT:
    def __init__(self, transcript: str = "Aaj 12 tiffin bike, 800 aaye") -> None:
        self.transcript = transcript
        self.calls = 0

    def transcribe_file(self, audio_path: Path, *, mime_type: str | None = None) -> TranscriptionResult:
        self.calls += 1
        assert audio_path.exists()
        return TranscriptionResult(ok=True, transcript=self.transcript, language_code="hi-IN")

    def transcribe_bytes(
        self, audio_bytes: bytes, *, filename: str = "audio.ogg", mime_type: str | None = None
    ) -> TranscriptionResult:
        self.calls += 1
        return TranscriptionResult(ok=True, transcript=self.transcript, language_code="hi-IN")


class FakeLLM:
    def __init__(self, responses: list[str] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls = 0

    def complete_json(self, system_prompt: str, user_message: str) -> str:
        self.calls += 1
        assert self.responses, "Unexpected LLM call"
        return self.responses.pop(0)


class FakeTTS:
    def synthesize(self, text: str) -> SynthesisResult:
        return SynthesisResult(ok=True, audio_bytes=b"OggS-reply", mime_type="audio/ogg", extension=".ogg")


def test_telegram_requires_token_and_hashes_chat_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "replace-with-telegram-bot-token")
    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_BOT_TOKEN"):
        create_telegram_client_from_env()

    uid = hash_telegram_user_id(CHAT_ID, HMAC_SECRET)
    assert uid.startswith("tg_")
    assert str(CHAT_ID) not in uid
    assert uid == hash_telegram_user_id(CHAT_ID, HMAC_SECRET)


def test_telegram_consent_blocks_unconsented_voice_and_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "tg_consent.db"
    init_db(db_path)
    tg = RecordingTelegram()
    stt = FakeSTT()
    llm = FakeLLM([])

    voice_update = {
        "update_id": 1,
        "message": {
            "message_id": 10,
            "chat": {"id": CHAT_ID},
            "voice": {"file_id": "vf-1", "duration": 5, "mime_type": "audio/ogg"},
        },
    }
    with caplog.at_level(logging.DEBUG):
        assert process_telegram_update(
            voice_update,
            db_path=db_path,
            hmac_secret=HMAC_SECRET,
            tg_client=tg,
            stt_provider=stt,
            llm_client=llm,
        )

    assert tg.downloads == []
    assert stt.calls == 0
    assert llm.calls == 0
    assert tg.texts == [CONSENT_PROMPT_HI]
    assert get_consent(db_path, hash_telegram_user_id(CHAT_ID, HMAC_SECRET)).status == "prompted"
    assert str(CHAT_ID) not in caplog.text


def test_telegram_voice_to_ledger_dedup_voice_reply_and_pdf(tmp_path: Path) -> None:
    db_path = tmp_path / "tg_full.db"
    out_dir = tmp_path / "gen"
    out_dir.mkdir(parents=True)
    fake_pdf = out_dir / "business_passport_tg.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4 tg")

    init_db(db_path)
    uid = hash_telegram_user_id(CHAT_ID, HMAC_SECRET)
    grant_consent(db_path, uid)
    day = date(2026, 12, 29)
    tg = RecordingTelegram()
    stt = FakeSTT("Aaj 12 tiffin bike, 800 aaye")
    llm = FakeLLM(
        [
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {"date": day.isoformat(), "type": "sale", "item": "tiffin", "quantity": 12, "amount_inr": 800}
                    ],
                }
            )
        ]
    )

    # Voice note -> transcript shown + confirmation + optional voice reply.
    u_voice = {
        "update_id": 2,
        "message": {
            "message_id": 20,
            "chat": {"id": CHAT_ID},
            "voice": {"file_id": "vf-2", "duration": 6, "mime_type": "audio/ogg"},
        },
    }
    assert process_telegram_update(
        u_voice,
        db_path=db_path,
        hmac_secret=HMAC_SECRET,
        tg_client=tg,
        stt_provider=stt,
        llm_client=llm,
        tts_provider=FakeTTS(),
        reference_date=day,
        output_dir=out_dir,
    )
    # Duplicate update ignored.
    assert not process_telegram_update(
        u_voice,
        db_path=db_path,
        hmac_secret=HMAC_SECRET,
        tg_client=tg,
        stt_provider=stt,
        llm_client=llm,
        tts_provider=FakeTTS(),
        reference_date=day,
        output_dir=out_dir,
    )
    assert llm.calls == 1
    assert 'Maine suna: "Aaj 12 tiffin bike, 800 aaye"' in tg.texts[0]
    assert len(tg.voices) == 1
    assert list_entries_for_date(db_path, uid, day) == []

    # Too-long voice note (>30s) rejected BEFORE download.
    u_long = {
        "update_id": 3,
        "message": {
            "message_id": 21,
            "chat": {"id": CHAT_ID},
            "voice": {"file_id": "vf-long", "duration": 45, "mime_type": "audio/ogg"},
        },
    }
    process_telegram_update(
        u_long,
        db_path=db_path,
        hmac_secret=HMAC_SECRET,
        tg_client=tg,
        stt_provider=stt,
        llm_client=llm,
        reference_date=day,
    )
    assert tg.texts[-1] == AUDIO_TOO_LONG_MESSAGE_HI
    assert "vf-long" not in tg.downloads

    # Confirm with "haan" saves entry.
    u_haan = {
        "update_id": 4,
        "message": {"message_id": 22, "chat": {"id": CHAT_ID}, "text": "Haan."},
    }
    process_telegram_update(
        u_haan,
        db_path=db_path,
        hmac_secret=HMAC_SECRET,
        tg_client=tg,
        stt_provider=stt,
        llm_client=llm,
        reference_date=day,
    )
    assert len(list_entries_for_date(db_path, uid, day)) == 1

    # Passport sends PDF document.
    u_pdf = {
        "update_id": 5,
        "message": {"message_id": 23, "chat": {"id": CHAT_ID}, "text": "passport"},
    }
    with patch(
        "app.extraction.commands.build_passport",
        return_value={
            "pdf_path": str(fake_pdf),
            "period_start": day.isoformat(),
            "period_end": day.isoformat(),
            "days_recorded": 1,
            "disclaimer": "Self-reported records, not independently verified.",
        },
    ):
        process_telegram_update(
            u_pdf,
            db_path=db_path,
            hmac_secret=HMAC_SECRET,
            tg_client=tg,
            stt_provider=stt,
            llm_client=llm,
            reference_date=day,
            output_dir=out_dir,
        )
    assert tg.docs == [("business_passport_tg.pdf", b"%PDF-1.4 tg")]


def test_bot_api_client_endpoints_via_httpx_mock() -> None:
    seen: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path))
        if req.url.path.endswith("/getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        if req.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/a.oga"}})
        if req.url.path.endswith("/voice/a.oga"):
            return httpx.Response(200, content=b"OggS-file")
        return httpx.Response(200, json={"ok": True, "result": {}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = BotAPITelegramClient(bot_token="123:FAKE_TOKEN", http_client=http_client)
        assert client.get_updates(offset=1, timeout=1) == []
        client.send_text(CHAT_ID, "Namaste")
        dl = client.download_file("fid-1")
        client.send_document(CHAT_ID, b"%PDF", filename="p.pdf", caption="cap")
        client.send_voice(CHAT_ID, b"OggS-v", filename="reply.ogg")

    assert dl.data == b"OggS-file"
    assert ("POST", "/bot123:FAKE_TOKEN/sendMessage") in seen
    assert ("POST", "/bot123:FAKE_TOKEN/sendDocument") in seen
    assert ("POST", "/bot123:FAKE_TOKEN/sendVoice") in seen

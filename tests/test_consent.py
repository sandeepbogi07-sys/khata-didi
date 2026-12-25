from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.channels.processor import process_webhook_payload
from app.channels.security import hash_sender_id
from app.channels.whatsapp_client import DownloadedMedia
from app.extraction.consent import (
    CONSENT_DECLINED_HI,
    CONSENT_GRANTED_HI,
    CONSENT_PROMPT_HI,
    CONSENT_WITHDRAWN_HI,
    get_consent,
    has_consent,
    mark_consent_prompted,
)
from app.extraction.conversation import handle_message
from app.ledger.db import get_draft, init_db, list_entries_for_date, save_entries, upsert_draft
from app.ledger.models import LedgerEntry
from app.main import app, get_db_path, get_llm_client
from app.speech.transcriber import TranscriptionResult


class FakeLLMClient:
    def __init__(self, responses: list[str] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls = 0

    def complete_json(self, system_prompt: str, user_message: str) -> str:
        self.calls += 1
        assert self.responses, "FakeLLMClient should not have been called or ran out of responses"
        return self.responses.pop(0)


class FakeWhatsAppClient:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.downloaded_ids: list[str] = []

    def send_text(self, to_phone: str, body: str) -> None:
        self.sent.append((to_phone, body))

    def download_media(self, media_id: str) -> DownloadedMedia:
        self.downloaded_ids.append(media_id)
        return DownloadedMedia(data=b"OggS-audio", mime_type="audio/ogg; codecs=opus")


class FakeSTTProvider:
    def __init__(self) -> None:
        self.calls = 0

    def transcribe_file(
        self, audio_path: Path, *, mime_type: str | None = None
    ) -> TranscriptionResult:
        self.calls += 1
        return TranscriptionResult(ok=True, transcript="12 tiffin 800", language_code="hi-IN")

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "audio.ogg",
        mime_type: str | None = None,
    ) -> TranscriptionResult:
        self.calls += 1
        return TranscriptionResult(ok=True, transcript="12 tiffin 800", language_code="hi-IN")


@pytest.fixture(autouse=True)
def _clear_overrides() -> None:
    yield
    app.dependency_overrides.clear()


def test_consent_message_states_purpose_ai_processing_and_band_karo() -> None:
    lower = CONSENT_PROMPT_HI.lower()
    assert "business records" in lower or "hisaab" in lower
    assert "summary" in lower
    assert "loan draft" in lower
    assert "ai" in lower
    assert "band karo" in lower
    assert "haan" in lower
    # Keep it concise and easy to read on WhatsApp.
    assert len(CONSENT_PROMPT_HI) < 500


def test_unconsented_text_message_asks_consent_without_calling_llm(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "consent_text.db"
    init_db(db_path)
    llm = FakeLLMClient([])
    secret_msg = "PRIVATE_UNCONSENTED_SALE_999"

    with caplog.at_level(logging.DEBUG):
        r1 = handle_message(
            db_path=db_path,
            llm_client=llm,
            user_id="didi-new",
            message=secret_msg,
            reference_date=date(2026, 12, 21),
        )

    assert r1.status == "consent_required"
    assert r1.saved is False
    assert r1.reply == CONSENT_PROMPT_HI
    assert llm.calls == 0
    assert get_draft(db_path, "didi-new") is None
    assert list_entries_for_date(db_path, "didi-new", date(2026, 12, 21)) == []
    assert secret_msg not in caplog.text

    record = get_consent(db_path, "didi-new")
    assert record is not None
    assert record.status == "prompted"
    assert record.consent_version == "v1"

    # Sending business data again before consenting still does NOT call LLM.
    r2 = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-new",
        message="Aaj 10 tiffin 700",
        reference_date=date(2026, 12, 21),
    )
    assert r2.status == "consent_required"
    assert llm.calls == 0


def test_unconsented_voice_note_never_downloads_or_calls_stt(tmp_path: Path) -> None:
    db_path = tmp_path / "consent_voice.db"
    init_db(db_path)
    wa = FakeWhatsAppClient()
    stt = FakeSTTProvider()
    llm = FakeLLMClient([])
    hmac_secret = "test-hmac-secret"
    phone = "919876543210"

    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "from": phone,
                                    "id": "wamid.voice.unconsented",
                                    "type": "audio",
                                    "audio": {"id": "media-secret-1", "mime_type": "audio/ogg; codecs=opus"},
                                }
                            ]
                        }
                    }
                ]
            }
        ],
    }

    process_webhook_payload(
        payload,
        db_path=db_path,
        hmac_secret=hmac_secret,
        wa_client=wa,
        stt_provider=stt,
        llm_client=llm,
        reference_date=date(2026, 12, 21),
    )

    assert wa.downloaded_ids == []
    assert stt.calls == 0
    assert llm.calls == 0
    assert wa.sent == [(phone, CONSENT_PROMPT_HI)]
    assert get_consent(db_path, hash_sender_id(phone, hmac_secret)).status == "prompted"


def test_consent_haan_never_confirms_a_pending_draft(tmp_path: Path) -> None:
    db_path = tmp_path / "consent_never_confirms.db"
    init_db(db_path)
    day = date(2026, 12, 21)
    llm = FakeLLMClient([])

    # Simulate a stale pending draft existing while consent is only "prompted".
    upsert_draft(
        db_path,
        user_id="didi-stale",
        status="awaiting_confirmation",
        entries=[
            LedgerEntry(
                user_id="didi-stale",
                date=day,
                type="sale",
                item="tiffin",
                quantity=5,
                amount_inr=400,
            )
        ],
    )
    mark_consent_prompted(db_path, "didi-stale")

    r_grant = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="didi-stale",
        message="haan",
        reference_date=day,
    )

    assert r_grant.status == "consent_granted"
    assert r_grant.saved is False
    assert r_grant.reply == CONSENT_GRANTED_HI
    assert has_consent(db_path, "didi-stale") is True
    # The stale draft MUST NOT have been committed by the consent "haan".
    assert list_entries_for_date(db_path, "didi-stale", day) == []
    assert llm.calls == 0


def test_decline_and_reprompt_consent_flow_isolated_by_user(tmp_path: Path) -> None:
    db_path = tmp_path / "consent_decline.db"
    init_db(db_path)
    day = date(2026, 12, 21)
    llm = FakeLLMClient(
        [
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {
                            "date": day.isoformat(),
                            "type": "sale",
                            "item": "chai",
                            "quantity": 2,
                            "amount_inr": 20,
                            "payment_status": "settled",
                        }
                    ],
                }
            )
        ]
    )

    handle_message(db_path=db_path, llm_client=llm, user_id="u-a", message="hi", reference_date=day)
    r_dec = handle_message(
        db_path=db_path, llm_client=llm, user_id="u-a", message="nahi", reference_date=day
    )
    assert r_dec.status == "consent_withdrawn"
    assert r_dec.reply == CONSENT_DECLINED_HI
    assert get_consent(db_path, "u-a").status == "declined"

    # Next message re-prompts cleanly.
    r_reprompt = handle_message(
        db_path=db_path, llm_client=llm, user_id="u-a", message="2 chai 20", reference_date=day
    )
    assert r_reprompt.status == "consent_required"
    assert llm.calls == 0

    # Granting consent for u-a does NOT grant consent for u-b.
    handle_message(db_path=db_path, llm_client=llm, user_id="u-a", message="sehmat", reference_date=day)
    assert has_consent(db_path, "u-a") is True
    assert has_consent(db_path, "u-b") is False

    r_ok = handle_message(
        db_path=db_path, llm_client=llm, user_id="u-a", message="2 chai 20", reference_date=day
    )
    assert r_ok.status == "awaiting_confirmation"
    assert llm.calls == 1

    r_b = handle_message(
        db_path=db_path, llm_client=llm, user_id="u-b", message="2 chai 20", reference_date=day
    )
    assert r_b.status == "consent_required"
    assert llm.calls == 1


@pytest.mark.parametrize("withdraw_cmd", ["band karo", "Band karo.", "बंद करो।"])
def test_band_karo_withdraws_discards_draft_keeps_saved_entries_and_stops_processing(
    tmp_path: Path, withdraw_cmd: str
) -> None:
    db_path = tmp_path / "band_karo.db"
    init_db(db_path)
    day = date(2026, 12, 21)
    llm = FakeLLMClient(
        [
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {
                            "date": day.isoformat(),
                            "type": "sale",
                            "item": "tiffin",
                            "quantity": 10,
                            "amount_inr": 700,
                            "payment_status": "settled",
                        }
                    ],
                }
            )
        ]
    )

    # Save one confirmed entry first.
    save_entries(
        db_path,
        "didi-1",
        [
            LedgerEntry(
                user_id="didi-1",
                date=day,
                type="sale",
                item="roti",
                quantity=5,
                amount_inr=100,
            )
        ],
    )

    # Grant consent and create a pending draft.
    handle_message(db_path=db_path, llm_client=llm, user_id="didi-1", message="hi", reference_date=day)
    handle_message(db_path=db_path, llm_client=llm, user_id="didi-1", message="haan", reference_date=day)
    r_draft = handle_message(
        db_path=db_path, llm_client=llm, user_id="didi-1", message="10 tiffin 700", reference_date=day
    )
    assert r_draft.status == "awaiting_confirmation"
    assert get_draft(db_path, "didi-1") is not None

    # Withdraw with "band karo".
    r_withdraw = handle_message(
        db_path=db_path, llm_client=llm, user_id="didi-1", message=withdraw_cmd, reference_date=day
    )
    assert r_withdraw.status == "consent_withdrawn"
    assert r_withdraw.saved is False
    assert r_withdraw.reply == CONSENT_WITHDRAWN_HI
    assert "delete" in r_withdraw.reply.lower()
    assert "safe" in r_withdraw.reply.lower()
    assert get_consent(db_path, "didi-1").status == "withdrawn"
    assert get_draft(db_path, "didi-1") is None
    # Previously saved entries stay intact.
    assert len(list_entries_for_date(db_path, "didi-1", day)) == 1

    # Processing stops until user consents again.
    r_blocked = handle_message(
        db_path=db_path, llm_client=llm, user_id="didi-1", message="sabzi 300", reference_date=day
    )
    assert r_blocked.status == "consent_required"
    assert llm.calls == 1


def test_dev_endpoints_disabled_by_default_and_require_dev_api_key_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "dev_gate.db"
    init_db(db_path)
    app.dependency_overrides[get_db_path] = lambda: db_path
    app.dependency_overrides[get_llm_client] = lambda: FakeLLMClient([])
    client = TestClient(app)

    # Disabled by default -> 404 on both POST /message and GET /totals.
    monkeypatch.delenv("ENABLE_DEV_ENDPOINTS", raising=False)
    monkeypatch.delenv("DEV_API_KEY", raising=False)
    assert client.post("/message", json={"user_id": "u1", "message": "hi"}).status_code == 404
    assert client.get("/totals?user_id=u1").status_code == 404

    # Enabled with missing/placeholder DEV_API_KEY -> 503.
    monkeypatch.setenv("ENABLE_DEV_ENDPOINTS", "true")
    monkeypatch.setenv("DEV_API_KEY", "replace-with-dev-api-key")
    assert client.post("/message", json={"user_id": "u1", "message": "hi"}).status_code == 503
    assert client.get("/totals?user_id=u1").status_code == 503

    # Enabled with real DEV_API_KEY: missing or wrong key (e.g. via tunnel) -> 401.
    monkeypatch.setenv("DEV_API_KEY", "local-secret-dev-key")
    assert client.post("/message", json={"user_id": "u1", "message": "hi"}).status_code == 401
    assert (
        client.post(
            "/message",
            json={"user_id": "u1", "message": "hi"},
            headers={"X-Dev-API-Key": "wrong-key"},
        ).status_code
        == 401
    )
    assert client.get("/totals?user_id=u1").status_code == 401

    # Valid X-Dev-API-Key -> 200.
    r_msg = client.post(
        "/message",
        json={"user_id": "u1", "message": "hi"},
        headers={"X-Dev-API-Key": "local-secret-dev-key"},
    )
    assert r_msg.status_code == 200
    assert r_msg.json()["status"] == "consent_required"

    r_tot = client.get(
        "/totals?user_id=u1",
        headers={"X-Dev-API-Key": "local-secret-dev-key"},
    )
    assert r_tot.status_code == 200
    assert r_tot.json()["total_sales_inr"] == 0

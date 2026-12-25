from __future__ import annotations

import hashlib
import hmac
import json
import logging
import struct
import threading
import time
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.channels.processor import (
    PROCESSING_ERROR_MESSAGE_HI,
    UNSUPPORTED_MESSAGE_HI,
    process_webhook_payload,
)
from app.channels.security import hash_sender_id
from app.channels.webhook import (
    WebhookSecurityConfig,
    get_stt_provider,
    get_webhook_db_path,
    get_webhook_llm_client,
    get_webhook_security_config,
    get_whatsapp_client,
)
from app.channels.whatsapp_client import DownloadedMedia, MetaWhatsAppClient
from app.config import today_ist
from app.extraction.consent import grant_consent
from app.extraction.conversation import handle_message
from app.ledger.db import get_draft, init_db, list_entries_for_date
from app.main import app
from app.speech.transcriber import (
    AUDIO_TOO_LONG_MESSAGE_HI,
    REPEAT_AUDIO_MESSAGE_HI,
    SarvamSpeechToText,
    TranscriptionResult,
    get_ogg_opus_duration_seconds,
)

APP_SECRET = "test-meta-app-secret"
VERIFY_TOKEN = "test-verify-token"
HMAC_SECRET = "test-hmac-secret"
TEST_PHONE = "919876543210"


def _sign(raw_body: bytes, secret: str = APP_SECRET) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _make_text_webhook_payload(message_id: str, phone: str, text: str) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "messages": [
                                {
                                    "from": phone,
                                    "id": message_id,
                                    "timestamp": "1766320000",
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def _make_audio_webhook_payload(message_id: str, phone: str, media_id: str) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "messages": [
                                {
                                    "from": phone,
                                    "id": message_id,
                                    "timestamp": "1766320000",
                                    "type": "audio",
                                    "audio": {
                                        "id": media_id,
                                        "mime_type": "audio/ogg; codecs=opus",
                                        "voice": True,
                                    },
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def _build_synthetic_ogg_opus(duration_seconds: float, pre_skip: int = 312) -> bytes:
    """Build a minimal two-page OGG/Opus byte stream with the requested duration."""
    granule = int(duration_seconds * 48000) + pre_skip
    opus_head = b"OpusHead" + struct.pack("<BBHIhB", 1, 1, pre_skip, 48000, 0, 0)
    page1 = (
        b"OggS"
        + struct.pack("<BBqIIIB", 0, 0x02, 0, 1, 0, 0, 1)
        + bytes([len(opus_head)])
        + opus_head
    )
    page2 = (
        b"OggS"
        + struct.pack("<BBqIIIB", 0, 0x04, granule, 1, 1, 0, 1)
        + bytes([4])
        + b"\x00\x00\x00\x00"
    )
    return page1 + page2


class FakeWhatsAppClient:
    def __init__(self, media: DownloadedMedia | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self.downloaded_ids: list[str] = []
        self.media = media or DownloadedMedia(data=b"OggS-audio", mime_type="audio/ogg; codecs=opus")

    def send_text(self, to_phone: str, body: str) -> None:
        self.sent.append((to_phone, body))

    def download_media(self, media_id: str) -> DownloadedMedia:
        self.downloaded_ids.append(media_id)
        return self.media


class FakeSTTProvider:
    def __init__(self, result: TranscriptionResult) -> None:
        self.result = result
        self.calls = 0

    def transcribe_file(
        self, audio_path: Path, *, mime_type: str | None = None
    ) -> TranscriptionResult:
        self.calls += 1
        assert audio_path.exists()
        return self.result

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "audio.ogg",
        mime_type: str | None = None,
    ) -> TranscriptionResult:
        self.calls += 1
        return self.result


class FakeLLMClient:
    def __init__(self, responses: list[str] | None = None, *, error: Exception | None = None) -> None:
        self.responses = list(responses or [])
        self.error = error
        self.calls = 0

    def complete_json(self, system_prompt: str, user_message: str) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.responses, "FakeLLMClient ran out of responses"
        return self.responses.pop(0)


@pytest.fixture(autouse=True)
def _clear_overrides() -> None:
    yield
    app.dependency_overrides.clear()


def _wire_app(
    tmp_path: Path,
    *,
    sec: WebhookSecurityConfig | None = None,
    wa_client: FakeWhatsAppClient | None = None,
    stt_provider: FakeSTTProvider | None = None,
    llm_client: FakeLLMClient | None = None,
) -> tuple[TestClient, Path, FakeWhatsAppClient, FakeSTTProvider, FakeLLMClient]:
    db_path = tmp_path / "wa_test.db"
    init_db(db_path)
    grant_consent(db_path, hash_sender_id(TEST_PHONE, HMAC_SECRET))
    sec_cfg = sec or WebhookSecurityConfig(
        app_secret=APP_SECRET,
        verify_token=VERIFY_TOKEN,
        hmac_secret=HMAC_SECRET,
    )
    wa = wa_client or FakeWhatsAppClient()
    stt = stt_provider or FakeSTTProvider(
        TranscriptionResult(ok=True, transcript="Aaj 12 tiffin bike, 800 aaye", language_code="hi-IN")
    )
    llm = llm_client or FakeLLMClient()

    app.dependency_overrides[get_webhook_security_config] = lambda: sec_cfg
    app.dependency_overrides[get_webhook_db_path] = lambda: db_path
    app.dependency_overrides[get_whatsapp_client] = lambda: wa
    app.dependency_overrides[get_stt_provider] = lambda: stt
    app.dependency_overrides[get_webhook_llm_client] = lambda: llm
    return TestClient(app), db_path, wa, stt, llm


@pytest.mark.parametrize(
    "bad_sec",
    [
        WebhookSecurityConfig(app_secret=None, verify_token=VERIFY_TOKEN, hmac_secret=HMAC_SECRET),
        WebhookSecurityConfig(
            app_secret="replace-with-app-secret", verify_token=VERIFY_TOKEN, hmac_secret=HMAC_SECRET
        ),
        WebhookSecurityConfig(app_secret=APP_SECRET, verify_token="", hmac_secret=HMAC_SECRET),
        WebhookSecurityConfig(
            app_secret=APP_SECRET,
            verify_token="replace-with-verify-token",
            hmac_secret=HMAC_SECRET,
        ),
        WebhookSecurityConfig(app_secret=APP_SECRET, verify_token=VERIFY_TOKEN, hmac_secret=None),
        WebhookSecurityConfig(
            app_secret=APP_SECRET,
            verify_token=VERIFY_TOKEN,
            hmac_secret="replace-with-random-hmac-secret",
        ),
    ],
)
def test_webhook_rejects_all_requests_when_any_secret_missing_or_placeholder(
    tmp_path: Path, bad_sec: WebhookSecurityConfig
) -> None:
    client, _, wa, _, llm = _wire_app(tmp_path, sec=bad_sec)

    r_get = client.get(
        "/webhook/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "123"},
    )
    assert r_get.status_code == 503

    raw = json.dumps(_make_text_webhook_payload("wamid.1", TEST_PHONE, "hi")).encode("utf-8")
    r_post = client.post(
        "/webhook/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw)},
    )
    assert r_post.status_code == 503
    assert wa.sent == []
    assert llm.calls == 0


def test_webhook_get_verification_and_post_signature_checks(tmp_path: Path) -> None:
    client, _, _, _, _ = _wire_app(tmp_path)

    r_ok = client.get(
        "/webhook/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": VERIFY_TOKEN,
            "hub.challenge": "challenge-xyz",
        },
    )
    assert r_ok.status_code == 200
    assert r_ok.text == "challenge-xyz"

    r_bad_token = client.get(
        "/webhook/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "123"},
    )
    assert r_bad_token.status_code == 403

    r_missing = client.get("/webhook/whatsapp", params={"hub.mode": "subscribe"})
    assert r_missing.status_code == 400

    raw = json.dumps({"entry": []}).encode("utf-8")
    assert (
        client.post("/webhook/whatsapp", content=raw, headers={"Content-Type": "application/json"}).status_code
        == 401
    )
    assert (
        client.post(
            "/webhook/whatsapp",
            content=raw,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw, "wrong")},
        ).status_code
        == 403
    )
    tampered = json.dumps({"entry": [1]}).encode("utf-8")
    assert (
        client.post(
            "/webhook/whatsapp",
            content=tampered,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw)},
        ).status_code
        == 403
    )


def test_text_message_uses_hmac_user_id_ignores_duplicates_and_confirms(tmp_path: Path) -> None:
    today = today_ist()
    llm_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": today.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                    "payment_status": "settled",
                }
            ],
        }
    )
    client, db_path, wa, _, llm = _wire_app(tmp_path, llm_client=FakeLLMClient([llm_json]))

    raw = json.dumps(
        _make_text_webhook_payload("wamid.dup1", TEST_PHONE, "Aaj 12 tiffin bike, 800 aaye")
    ).encode("utf-8")
    r1 = client.post(
        "/webhook/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw)},
    )
    assert r1.status_code == 200
    assert r1.json() == {"status": "received"}

    # Duplicate delivery with same message_id must be ignored.
    r_dup = client.post(
        "/webhook/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw)},
    )
    assert r_dup.status_code == 200
    assert llm.calls == 1
    assert len(wa.sent) == 1
    assert "baan" not in wa.sent[0][1].lower()
    assert "haan" in wa.sent[0][1].lower()
    assert "kripya jaanch lein" in wa.sent[0][1].lower()

    hashed_id = hash_sender_id(TEST_PHONE, HMAC_SECRET)
    assert hashed_id.startswith("wa_")
    assert TEST_PHONE not in hashed_id
    assert get_draft(db_path, hashed_id) is not None
    assert list_entries_for_date(db_path, TEST_PHONE, today) == []
    assert list_entries_for_date(db_path, hashed_id, today) == []

    # Confirm with spoken/punctuated variant "हाँ।"
    raw_confirm = json.dumps(
        _make_text_webhook_payload("wamid.confirm1", TEST_PHONE, "हाँ।")
    ).encode("utf-8")
    r2 = client.post(
        "/webhook/whatsapp",
        content=raw_confirm,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw_confirm)},
    )
    assert r2.status_code == 200
    assert len(list_entries_for_date(db_path, hashed_id, today)) == 1
    assert "save ho gaya" in wa.sent[1][1].lower()


def test_voice_note_shows_what_was_heard_and_handles_stt_failure(tmp_path: Path) -> None:
    today = today_ist()
    llm_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": today.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                    "payment_status": "settled",
                }
            ],
        }
    )
    client, _, wa, stt, llm = _wire_app(tmp_path, llm_client=FakeLLMClient([llm_json]))

    raw = json.dumps(_make_audio_webhook_payload("wamid.aud1", TEST_PHONE, "media-123")).encode("utf-8")
    resp = client.post(
        "/webhook/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw)},
    )
    assert resp.status_code == 200
    assert wa.downloaded_ids == ["media-123"]
    assert stt.calls == 1
    assert 'Maine suna: "Aaj 12 tiffin bike, 800 aaye"' in wa.sent[0][1]
    assert 'haan' in wa.sent[0][1].lower()

    # STT failure sends simple Hindi repeat prompt and never calls LLM.
    client_fail, _, wa_fail, _, llm_fail = _wire_app(
        tmp_path,
        stt_provider=FakeSTTProvider(
            TranscriptionResult(ok=False, error_reason="stt_http_500", user_message=REPEAT_AUDIO_MESSAGE_HI)
        ),
        llm_client=FakeLLMClient([]),
    )
    raw_fail = json.dumps(_make_audio_webhook_payload("wamid.aud2", TEST_PHONE, "media-999")).encode("utf-8")
    resp_fail = client_fail.post(
        "/webhook/whatsapp",
        content=raw_fail,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw_fail)},
    )
    assert resp_fail.status_code == 200
    assert llm_fail.calls == 0
    assert wa_fail.sent == [(TEST_PHONE, REPEAT_AUDIO_MESSAGE_HI)]


def test_long_audio_over_30_seconds_returns_clear_hindi_reply(tmp_path: Path) -> None:
    long_ogg = _build_synthetic_ogg_opus(35.0)
    duration = get_ogg_opus_duration_seconds(long_ogg)
    assert duration is not None and duration > 30.0

    # Must NOT hit Sarvam HTTP endpoint when OGG/Opus duration exceeds 30s.
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: (_ for _ in ()).throw(AssertionError("Should reject >30s locally"))
        )
    ) as http_client:
        stt = SarvamSpeechToText(
            api_key="test-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            http_client=http_client,
        )
        res = stt.transcribe_bytes(long_ogg, filename="long.ogg", mime_type="audio/ogg; codecs=opus")
    assert res.ok is False
    assert res.error_reason == "audio_too_long"
    assert res.user_message == AUDIO_TOO_LONG_MESSAGE_HI

    # Also test API 400 duration error fallback (e.g. for MP3/M4A files).
    def api_duration_err(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": {"code": "invalid_request_error", "message": "Audio duration exceeds 30 seconds"}}
        )

    with httpx.Client(transport=httpx.MockTransport(api_duration_err)) as http_client:
        stt_mp3 = SarvamSpeechToText(
            api_key="test-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            http_client=http_client,
        )
        res_mp3 = stt_mp3.transcribe_bytes(b"ID3-mp3-data", filename="long.mp3", mime_type="audio/mpeg")
    assert res_mp3.ok is False
    assert res_mp3.error_reason == "audio_too_long"
    assert res_mp3.user_message == AUDIO_TOO_LONG_MESSAGE_HI

    # End-to-end WhatsApp webhook reply uses the clear Hindi >30s message.
    client, _, wa, _, llm = _wire_app(
        tmp_path,
        wa_client=FakeWhatsAppClient(
            media=DownloadedMedia(data=long_ogg, mime_type="audio/ogg; codecs=opus")
        ),
        stt_provider=FakeSTTProvider(res),
    )
    raw = json.dumps(_make_audio_webhook_payload("wamid.long", TEST_PHONE, "media-long")).encode("utf-8")
    client.post(
        "/webhook/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw)},
    )
    assert llm.calls == 0
    assert wa.sent == [(TEST_PHONE, AUDIO_TOO_LONG_MESSAGE_HI)]


def test_background_failure_sends_hindi_please_send_again_reply(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret_text = "SECRET_WA_TEXT_777888"
    client, _, wa, _, _ = _wire_app(
        tmp_path,
        llm_client=FakeLLMClient(error=RuntimeError("LLM exploded")),
    )
    raw = json.dumps(_make_text_webhook_payload("wamid.err1", TEST_PHONE, secret_text)).encode("utf-8")

    with caplog.at_level(logging.DEBUG):
        resp = client.post(
            "/webhook/whatsapp",
            content=raw,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw)},
        )

    assert resp.status_code == 200
    assert wa.sent == [(TEST_PHONE, PROCESSING_ERROR_MESSAGE_HI)]
    assert secret_text not in caplog.text
    assert TEST_PHONE not in caplog.text
    assert APP_SECRET not in caplog.text


def test_same_user_messages_are_processed_serially(tmp_path: Path) -> None:
    db_path = tmp_path / "serial.db"
    init_db(db_path)
    grant_consent(db_path, hash_sender_id(TEST_PHONE, HMAC_SECRET))
    today = today_ist()
    wa = FakeWhatsAppClient()
    stt = FakeSTTProvider(TranscriptionResult(ok=True, transcript="unused", language_code="hi-IN"))

    active = 0
    max_active = 0
    guard = threading.Lock()

    class SlowFakeLLM:
        def __init__(self) -> None:
            self.n = 0

        def complete_json(self, system_prompt: str, user_message: str) -> str:
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
                self.n += 1
                idx = self.n
            time.sleep(0.1)
            with guard:
                active -= 1
            if idx == 1:
                return json.dumps(
                    {
                        "action": "add",
                        "entries": [
                            {
                                "date": today.isoformat(),
                                "type": "sale",
                                "item": "tiffin",
                                "quantity": 12,
                                "amount_inr": 800,
                                "payment_status": "settled",
                            }
                        ],
                    }
                )
            return json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {
                            "date": today.isoformat(),
                            "type": "expense",
                            "item": "sabzi",
                            "quantity": None,
                            "amount_inr": 300,
                            "payment_status": "settled",
                        }
                    ],
                }
            )

    llm = SlowFakeLLM()
    p1 = _make_text_webhook_payload("wamid.s1", TEST_PHONE, "12 tiffin 800")
    p2 = _make_text_webhook_payload("wamid.s2", TEST_PHONE, "sabzi 300")

    t1 = threading.Thread(
        target=process_webhook_payload,
        args=(p1,),
        kwargs={
            "db_path": db_path,
            "hmac_secret": HMAC_SECRET,
            "wa_client": wa,
            "stt_provider": stt,
            "llm_client": llm,
            "reference_date": today,
        },
    )
    t2 = threading.Thread(
        target=process_webhook_payload,
        args=(p2,),
        kwargs={
            "db_path": db_path,
            "hmac_secret": HMAC_SECRET,
            "wa_client": wa,
            "stt_provider": stt,
            "llm_client": llm,
            "reference_date": today,
        },
    )
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert max_active == 1
    draft = get_draft(db_path, hash_sender_id(TEST_PHONE, HMAC_SECRET))
    assert draft is not None
    assert {e.item for e in draft.entries} == {"tiffin", "sabzi"}


@pytest.mark.parametrize("confirm_text", ["Haan.", "हाँ", "हां", "हाँ।", "Haan ji!"])
def test_spoken_confirmation_variants_save_entries(tmp_path: Path, confirm_text: str) -> None:
    db_path = tmp_path / "confirm_var.db"
    init_db(db_path)
    grant_consent(db_path, "u1")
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
                            "quantity": 1,
                            "amount_inr": 80,
                            "payment_status": "settled",
                        }
                    ],
                }
            )
        ]
    )

    handle_message(db_path=db_path, llm_client=llm, user_id="u1", message="1 tiffin 80", reference_date=day)
    res = handle_message(db_path=db_path, llm_client=llm, user_id="u1", message=confirm_text, reference_date=day)
    assert res.saved is True
    assert len(list_entries_for_date(db_path, "u1", day)) == 1


def test_sentence_starting_with_haan_and_correction_is_not_confirmation(tmp_path: Path) -> None:
    db_path = tmp_path / "haan_correction.db"
    init_db(db_path)
    grant_consent(db_path, "u1")
    day = date(2026, 12, 21)
    llm = FakeLLMClient(
        [
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {
                            "date": day.isoformat(),
                            "type": "expense",
                            "item": "sabzi",
                            "quantity": None,
                            "amount_inr": 300,
                            "payment_status": "settled",
                        }
                    ],
                }
            ),
            json.dumps(
                {
                    "action": "update",
                    "entries": [
                        {
                            "date": day.isoformat(),
                            "type": "expense",
                            "item": "sabzi",
                            "quantity": None,
                            "amount_inr": 350,
                            "payment_status": "settled",
                        }
                    ],
                }
            ),
        ]
    )

    handle_message(db_path=db_path, llm_client=llm, user_id="u1", message="sabzi 300 ki", reference_date=day)
    r_corr = handle_message(
        db_path=db_path,
        llm_client=llm,
        user_id="u1",
        message="Haan, sabzi 350 ki thi",
        reference_date=day,
    )
    assert r_corr.saved is False
    assert r_corr.status == "awaiting_confirmation"
    assert int(r_corr.pending_entries[0].amount_inr) == 350
    assert list_entries_for_date(db_path, "u1", day) == []


def test_status_callback_ignored_and_unsupported_message_gets_hindi_reply(tmp_path: Path) -> None:
    status_payload = {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.st1", "status": "delivered"}]}}]}],
    }
    client, _, wa, stt, llm = _wire_app(tmp_path)
    raw = json.dumps(status_payload).encode("utf-8")
    client.post(
        "/webhook/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw)},
    )
    assert wa.sent == []
    assert stt.calls == 0
    assert llm.calls == 0

    img_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {"from": TEST_PHONE, "id": "wamid.img1", "type": "image", "image": {"id": "img-1"}}
                            ]
                        }
                    }
                ]
            }
        ],
    }
    raw_img = json.dumps(img_payload).encode("utf-8")
    client.post(
        "/webhook/whatsapp",
        content=raw_img,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign(raw_img)},
    )
    assert wa.sent == [(TEST_PHONE, UNSUPPORTED_MESSAGE_HI)]


def test_meta_whatsapp_client_send_text_and_two_step_media_download() -> None:
    requests_seen: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append((request.method, str(request.url), request.headers.get("Authorization")))
        if request.method == "POST":
            return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
        if request.url.host == "graph.facebook.com" and str(request.url).endswith("/media-42"):
            return httpx.Response(
                200,
                json={"url": "https://lookaside.fbsbx.com/wa/media-42", "mime_type": "audio/ogg; codecs=opus"},
            )
        return httpx.Response(200, content=b"OggS-downloaded")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        wa = MetaWhatsAppClient(
            access_token="meta-token",
            phone_number_id="123456",
            graph_api_version="v25.0",
            http_client=http_client,
        )
        wa.send_text(TEST_PHONE, "Namaste")
        media = wa.download_media("media-42")

    assert media.data == b"OggS-downloaded"
    assert media.mime_type == "audio/ogg; codecs=opus"
    assert requests_seen == [
        ("POST", "https://graph.facebook.com/v25.0/123456/messages", "Bearer meta-token"),
        ("GET", "https://graph.facebook.com/v25.0/media-42", "Bearer meta-token"),
        ("GET", "https://lookaside.fbsbx.com/wa/media-42", "Bearer meta-token"),
    ]

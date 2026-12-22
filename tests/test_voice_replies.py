from __future__ import annotations

import base64
import importlib.util
import json
import logging
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.channels.processor import process_webhook_payload
from app.channels.security import hash_sender_id
from app.channels.whatsapp_client import DownloadedMedia, MetaWhatsAppClient
from app.extraction.consent import grant_consent
from app.ledger.db import init_db
from app.speech.synthesizer import (
    SarvamTextToSpeech,
    SynthesisResult,
    TTSConfigurationError,
    create_sarvam_tts_from_env,
)
from app.speech.transcriber import TranscriptionResult


def test_sarvam_tts_request_shape_and_base64_decode() -> None:
    captured: dict[str, object] = {}
    audio_payload = b"OggS-fake-opus-voice-reply"
    b64 = base64.b64encode(audio_payload).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["api_key"] = request.headers.get("api-subscription-key")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"request_id": "req-1", "audios": [b64]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        tts = SarvamTextToSpeech(
            api_key="test-tts-key",
            base_url="https://api.sarvam.ai/text-to-speech",
            model="bulbul:v3",
            speaker="shubh",
            language_code="hi-IN",
            codec="opus",
            sample_rate=16000,
            http_client=http_client,
        )
        res = tts.synthesize("Save ho gaya.")

    assert res.ok is True
    assert res.audio_bytes == audio_payload
    assert res.mime_type == "audio/ogg"
    assert res.extension == ".ogg"
    assert captured["url"] == "https://api.sarvam.ai/text-to-speech"
    assert captured["api_key"] == "test-tts-key"
    assert captured["body"] == {
        "text": "Save ho gaya.",
        "target_language_code": "hi-IN",
        "model": "bulbul:v3",
        "speaker": "shubh",
        "output_audio_codec": "opus",
        "speech_sample_rate": 16000,
    }


def test_sarvam_tts_rejects_invalid_opus_sample_rate_and_missing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(TTSConfigurationError, match="TTS_SAMPLE_RATE"):
        SarvamTextToSpeech(
            api_key="real-key",
            base_url="https://api.sarvam.ai/text-to-speech",
            codec="opus",
            sample_rate=22050,
        )

    monkeypatch.setenv("TTS_API_KEY", "replace-with-tts-api-key")
    monkeypatch.setenv("TTS_BASE_URL", "https://api.sarvam.ai/text-to-speech")
    with pytest.raises(TTSConfigurationError, match="TTS_API_KEY"):
        create_sarvam_tts_from_env()


def test_sarvam_tts_retries_on_503_and_handles_bad_base64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.speech.synthesizer.time.sleep", lambda _s: None)
    calls = 0
    good_b64 = base64.b64encode(b"OggS-ok").decode("ascii")

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, json={"error": "temp"})
        return httpx.Response(200, json={"audios": [good_b64]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        tts = SarvamTextToSpeech(
            api_key="k",
            base_url="https://api.sarvam.ai/text-to-speech",
            http_client=http_client,
        )
        ok_res = tts.synthesize("Namaste")
    assert calls == 2
    assert ok_res.ok is True

    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"audios": ["!!!not-base64!!!"]})
        )
    ) as http_client:
        tts_bad = SarvamTextToSpeech(
            api_key="k",
            base_url="https://api.sarvam.ai/text-to-speech",
            http_client=http_client,
        )
        bad_res = tts_bad.synthesize("Namaste")
    assert bad_res.ok is False
    assert bad_res.error_reason == "tts_invalid_base64"


def test_meta_client_upload_media_send_audio_and_send_document() -> None:
    seen: list[tuple[str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = None
        if request.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(request.content.decode("utf-8"))
        seen.append((request.method, str(request.url), body))
        if str(request.url).endswith("/media"):
            return httpx.Response(200, json={"id": "media-up-1"})
        return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        wa = MetaWhatsAppClient(
            access_token="meta-tok",
            phone_number_id="999",
            graph_api_version="v25.0",
            http_client=http_client,
        )
        media_id = wa.upload_media(b"OggS-bytes", mime_type="audio/ogg", filename="reply.ogg")
        wa.send_audio("919876543210", media_id, is_voice=True)
        wa.send_document("919876543210", "doc-1", filename="passport.pdf", caption="Passport")

    assert media_id == "media-up-1"
    assert seen[0][1] == "https://graph.facebook.com/v25.0/999/media"
    assert seen[1][2] == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "919876543210",
        "type": "audio",
        "audio": {"id": "media-up-1", "is_voice": True},
    }
    assert seen[2][2] == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "919876543210",
        "type": "document",
        "document": {"id": "doc-1", "filename": "passport.pdf", "caption": "Passport"},
    }


def test_processor_sends_text_first_then_voice_reply_and_degrades_on_tts_failure(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "voice_reply.db"
    init_db(db_path)
    hmac_secret = "hmac-sec"
    phone = "919876543210"
    grant_consent(db_path, hash_sender_id(phone, hmac_secret))
    events: list[str] = []

    class RecordingWA:
        def send_text(self, to_phone: str, body: str) -> None:
            events.append(f"text:{to_phone}")

        def download_media(self, media_id: str) -> DownloadedMedia:
            return DownloadedMedia(data=b"OggS-in", mime_type="audio/ogg; codecs=opus")

        def upload_media(self, data: bytes, *, mime_type: str, filename: str) -> str:
            events.append(f"upload:{mime_type}")
            return "media-voice-1"

        def send_audio(self, to_phone: str, media_id: str, *, is_voice: bool = True) -> None:
            events.append(f"audio:{media_id}:voice={is_voice}")

        def send_document(self, to_phone: str, media_id: str, *, filename: str, caption: str | None = None) -> None:
            events.append(f"doc:{media_id}")

    class FakeSTT:
        def transcribe_file(self, audio_path: Path, *, mime_type: str | None = None) -> TranscriptionResult:
            return TranscriptionResult(ok=True, transcript="1 tiffin 80", language_code="hi-IN")

        def transcribe_bytes(self, audio_bytes: bytes, *, filename: str = "audio.ogg", mime_type: str | None = None) -> TranscriptionResult:
            return TranscriptionResult(ok=True, transcript="1 tiffin 80", language_code="hi-IN")

    class FakeLLM:
        def complete_json(self, system_prompt: str, user_message: str) -> str:
            return json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {"date": "2026-12-22", "type": "sale", "item": "tiffin", "quantity": 1, "amount_inr": 80}
                    ],
                }
            )

    class OkTTS:
        def synthesize(self, text: str) -> SynthesisResult:
            return SynthesisResult(ok=True, audio_bytes=b"OggS-reply", mime_type="audio/ogg", extension=".ogg")

    class FailTTS:
        def synthesize(self, text: str) -> SynthesisResult:
            raise RuntimeError("TTS down")

    payload_1 = {
        "entry": [{"changes": [{"value": {"messages": [{"from": phone, "id": "w.v1", "type": "audio", "audio": {"id": "m1"}}]}}]}]
    }
    with caplog.at_level(logging.DEBUG):
        process_webhook_payload(
            payload_1,
            db_path=db_path,
            hmac_secret=hmac_secret,
            wa_client=RecordingWA(),
            stt_provider=FakeSTT(),
            llm_client=FakeLLM(),
            tts_provider=OkTTS(),
            reference_date=date(2026, 12, 22),
        )
    assert events == [f"text:{phone}", "upload:audio/ogg", "audio:media-voice-1:voice=True"]
    assert phone not in caplog.text

    # Failure in TTS must NOT prevent text reply from arriving.
    events.clear()
    payload_2 = {
        "entry": [{"changes": [{"value": {"messages": [{"from": phone, "id": "w.v2", "type": "audio", "audio": {"id": "m2"}}]}}]}]
    }
    process_webhook_payload(
        payload_2,
        db_path=db_path,
        hmac_secret=hmac_secret,
        wa_client=RecordingWA(),
        stt_provider=FakeSTT(),
        llm_client=FakeLLM(),
        tts_provider=FailTTS(),
        reference_date=date(2026, 12, 22),
    )
    assert events == [f"text:{phone}"]


def test_try_tts_script_exits_cleanly_without_env_config(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "try_tts.py"
    spec = importlib.util.spec_from_file_location("try_tts", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    monkeypatch.setenv("TTS_API_KEY", "")
    monkeypatch.setenv("TTS_BASE_URL", "")
    assert module.main(["try_tts.py", "Namaste"]) == 1
    assert "Configuration error" in capsys.readouterr().err

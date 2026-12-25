from __future__ import annotations

import importlib.util
import logging
from pathlib import Path

import httpx
import pytest

from app.speech import audio_cleanup
from app.speech.transcriber import (
    REPEAT_AUDIO_MESSAGE_HI,
    SarvamSpeechToText,
    STTConfigurationError,
    TranscriptionResult,
    create_sarvam_stt_from_env,
)


def test_sarvam_uploads_whatsapp_ogg_opus_with_expected_headers_and_fields() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["api_key_header"] = request.headers.get("api-subscription-key")
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body_bytes"] = request.content
        return httpx.Response(
            200,
            json={
                "transcript": "Aaj 12 tiffin bike, 800 aaye",
                "language_code": "hi-IN",
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        stt = SarvamSpeechToText(
            api_key="test-sarvam-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            language_code="hi-IN",
            mode="codemix",
            http_client=http_client,
        )
        # Simulate WhatsApp voice note filename containing a phone number + codec param MIME.
        result = stt.transcribe_bytes(
            b"OggS-fake-opus-payload",
            filename="+919876543210_voice.opus",
            mime_type="audio/ogg; codecs=opus",
        )

    assert result.ok is True
    assert result.transcript == "Aaj 12 tiffin bike, 800 aaye"
    assert result.language_code == "hi-IN"
    assert captured["url"] == "https://api.sarvam.ai/speech-to-text"
    assert captured["api_key_header"] == "test-sarvam-key"
    assert "multipart/form-data" in str(captured["content_type"])
    raw_body = captured["body_bytes"]
    assert isinstance(raw_body, bytes)
    assert b"saaras:v4" in raw_body
    assert b"hi-IN" in raw_body
    assert b"codemix" in raw_body
    assert b"audio/ogg" in raw_body
    # Safe upload filename must NOT leak the phone number from the input filename.
    assert b"9876543210" not in raw_body
    assert b"voice_note.opus" in raw_body


def test_audio_file_is_deleted_after_success_and_after_failure(tmp_path: Path) -> None:
    audio_ok = tmp_path / "note_ok.ogg"
    audio_ok.write_bytes(b"OggS-ok")

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"transcript": "sabzi 300 ki", "language_code": "hi-IN"})

    with httpx.Client(transport=httpx.MockTransport(ok_handler)) as http_client:
        stt = SarvamSpeechToText(
            api_key="test-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            http_client=http_client,
        )
        res_ok = audio_cleanup.transcribe_and_delete_file(audio_ok, stt)

    assert res_ok.ok is True
    assert not audio_ok.exists()

    # Failure path: HTTP 500 must still delete the audio file and ask user to repeat.
    audio_fail = tmp_path / "note_fail.ogg"
    audio_fail.write_bytes(b"OggS-fail")

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "server error"})

    with httpx.Client(transport=httpx.MockTransport(fail_handler)) as http_client:
        stt_fail = SarvamSpeechToText(
            api_key="test-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            http_client=http_client,
        )
        res_fail = audio_cleanup.transcribe_and_delete_file(audio_fail, stt_fail)

    assert res_fail.ok is False
    assert res_fail.user_message == REPEAT_AUDIO_MESSAGE_HI
    assert not audio_fail.exists()


def test_temp_file_from_bytes_is_deleted_even_if_provider_raises() -> None:
    seen_paths: list[Path] = []

    class ExplodingProvider:
        def transcribe_file(
            self, audio_path: Path, *, mime_type: str | None = None
        ) -> TranscriptionResult:
            seen_paths.append(audio_path)
            assert audio_path.exists()
            raise RuntimeError("boom")

        def transcribe_bytes(
            self,
            audio_bytes: bytes,
            *,
            filename: str = "audio.ogg",
            mime_type: str | None = None,
        ) -> TranscriptionResult:
            raise AssertionError("not used")

    with pytest.raises(RuntimeError, match="boom"):
        audio_cleanup.transcribe_and_delete_bytes(b"OggS-data", ExplodingProvider())

    assert len(seen_paths) == 1
    assert not seen_paths[0].exists()


def test_error_timeout_empty_transcript_and_invalid_json_ask_to_repeat() -> None:
    responses = [
        httpx.Response(400, json={"error": "bad audio"}),
        httpx.Response(200, json={"transcript": "   "}),
        httpx.Response(200, text="not-json"),
    ]
    with httpx.Client(
        transport=httpx.MockTransport(lambda _req: responses.pop(0))
    ) as http_client:
        stt = SarvamSpeechToText(
            api_key="test-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            http_client=http_client,
        )
        r_http = stt.transcribe_bytes(b"OggS-1", filename="a.ogg")
        r_empty = stt.transcribe_bytes(b"OggS-2", filename="a.ogg")
        r_json = stt.transcribe_bytes(b"OggS-3", filename="a.ogg")

    for res in (r_http, r_empty, r_json):
        assert res.ok is False
        assert res.user_message == REPEAT_AUDIO_MESSAGE_HI

    def timeout_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    with httpx.Client(transport=httpx.MockTransport(timeout_handler)) as http_client:
        stt_timeout = SarvamSpeechToText(
            api_key="test-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            http_client=http_client,
        )
        r_timeout = stt_timeout.transcribe_bytes(b"OggS-4", filename="a.ogg")

    assert r_timeout.ok is False
    assert r_timeout.error_reason == "stt_request_failed"
    assert r_timeout.user_message == REPEAT_AUDIO_MESSAGE_HI


def test_empty_and_unsupported_audio_are_rejected() -> None:
    with httpx.Client(
        transport=httpx.MockTransport(lambda _req: (_ for _ in ()).throw(AssertionError("should not call API")))
    ) as http_client:
        stt = SarvamSpeechToText(
            api_key="test-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            http_client=http_client,
        )
        assert stt.transcribe_bytes(b"", filename="a.ogg").error_reason == "empty_audio"
        assert (
            stt.transcribe_bytes(b"data", filename="doc.pdf", mime_type="application/pdf").error_reason
            == "unsupported_audio_format"
        )
        assert (
            stt.transcribe_bytes(b"data", filename="notes.txt").error_reason
            == "unsupported_audio_format"
        )


def test_sarvam_retries_on_503(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0
    monkeypatch.setattr("app.speech.transcriber.time.sleep", lambda _s: None)

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"error": "temporary"})
        return httpx.Response(200, json={"transcript": "chai 50", "language_code": "hi-IN"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        stt = SarvamSpeechToText(
            api_key="test-key",
            base_url="https://api.sarvam.ai/speech-to-text",
            model="saaras:v4",
            http_client=http_client,
        )
        result = stt.transcribe_bytes(b"OggS-retry", filename="retry.ogg")

    assert attempts == 2
    assert result.ok is True
    assert result.transcript == "chai 50"


def test_missing_or_placeholder_stt_env_vars_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STT_API_KEY", "replace-with-stt-api-key")
    monkeypatch.setenv("STT_BASE_URL", "https://api.sarvam.ai/speech-to-text")
    monkeypatch.setenv("STT_MODEL", "saaras:v4")
    with pytest.raises(STTConfigurationError, match="STT_API_KEY"):
        create_sarvam_stt_from_env()

    monkeypatch.setenv("STT_API_KEY", "real-key")
    monkeypatch.setenv("STT_BASE_URL", "")
    with pytest.raises(STTConfigurationError, match="STT_BASE_URL"):
        create_sarvam_stt_from_env()

    monkeypatch.setenv("STT_BASE_URL", "https://api.sarvam.ai/speech-to-text")
    monkeypatch.setenv("STT_MODEL", "")
    with pytest.raises(STTConfigurationError, match="STT_MODEL"):
        create_sarvam_stt_from_env()


def test_replaceable_provider_interface_works_with_cleanup() -> None:
    class FakeProvider:
        def transcribe_file(
            self, audio_path: Path, *, mime_type: str | None = None
        ) -> TranscriptionResult:
            assert audio_path.suffix == ".ogg"
            return TranscriptionResult(ok=True, transcript="fake transcript", language_code="hi-IN")

        def transcribe_bytes(
            self,
            audio_bytes: bytes,
            *,
            filename: str = "audio.ogg",
            mime_type: str | None = None,
        ) -> TranscriptionResult:
            return TranscriptionResult(ok=True, transcript="fake transcript", language_code="hi-IN")

    result = audio_cleanup.transcribe_and_delete_bytes(b"OggS-fake", FakeProvider())
    assert result.ok is True
    assert result.transcript == "fake transcript"


def test_no_transcript_or_api_key_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    secret_transcript = "SECRET_VOICE_TRANSCRIPT_998877"
    secret_key = "SECRET_SARVAM_KEY_112233"

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"transcript": secret_transcript, "language_code": "hi-IN"}
        )

    with caplog.at_level(logging.DEBUG):
        with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
            stt = SarvamSpeechToText(
                api_key=secret_key,
                base_url="https://api.sarvam.ai/speech-to-text",
                model="saaras:v4",
                http_client=http_client,
            )
            result = stt.transcribe_bytes(b"OggS-secret", filename="secret.ogg")

    assert result.ok is True
    assert secret_transcript not in caplog.text
    assert secret_key not in caplog.text


def test_try_stt_script_exits_cleanly_without_env_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dummy_audio = tmp_path / "dummy.ogg"
    dummy_audio.write_bytes(b"OggS-dummy")

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "try_stt.py"
    spec = importlib.util.spec_from_file_location("try_stt", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    monkeypatch.setenv("STT_API_KEY", "")
    monkeypatch.setenv("STT_BASE_URL", "")
    monkeypatch.setenv("STT_MODEL", "")

    exit_code = module.main(["try_stt.py", str(dummy_audio)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Configuration error" in captured.err
    # Input file owned by the user must never be deleted by try_stt.py.
    assert dummy_audio.exists()

"""Replaceable speech-to-text interface and Sarvam AI REST implementation."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from app.config import is_missing_or_placeholder, load_dotenv

REPEAT_AUDIO_MESSAGE_HI = "Awaaz clear nahi aayi. Please dobara bolkar bhejein."
_RETRYABLE_STATUS_CODES = {429, 503}

_EXTENSION_TO_MIME: dict[str, str] = {
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
}

_ALLOWED_MIME_TYPES = {
    "audio/ogg",
    "audio/opus",
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/mpeg",
    "audio/mp3",
    "audio/mp4",
    "audio/m4a",
    "audio/x-m4a",
    "audio/aac",
    "audio/flac",
    "audio/webm",
}

_MIME_TO_EXTENSION: dict[str, str] = {
    "audio/ogg": ".ogg",
    "audio/opus": ".ogg",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/m4a": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/webm": ".webm",
}


class STTConfigurationError(RuntimeError):
    """Raised when required speech-to-text environment variables are missing or placeholders."""


@dataclass(frozen=True)
class TranscriptionResult:
    """Provider-agnostic result returned by any SpeechToTextProvider."""

    ok: bool
    transcript: str | None = None
    language_code: str | None = None
    error_reason: str | None = None
    user_message: str | None = None


class SpeechToTextProvider(Protocol):
    """Replaceable interface for audio transcription providers."""

    def transcribe_file(
        self, audio_path: Path, *, mime_type: str | None = None
    ) -> TranscriptionResult: ...

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "audio.ogg",
        mime_type: str | None = None,
    ) -> TranscriptionResult: ...


def normalize_mime_type(mime_type: str | None) -> str | None:
    """Strip codec/charset parameters (e.g. 'audio/ogg; codecs=opus' -> 'audio/ogg')."""
    if mime_type is None:
        return None
    base = mime_type.split(";", 1)[0].strip().lower()
    if not base:
        return None
    if base == "audio/opus":
        return "audio/ogg"
    return base


def resolve_audio_mime_and_filename(
    filename: str, mime_type: str | None = None
) -> tuple[str | None, str]:
    """Validate extension/MIME type and return (normalized_mime_or_None, safe_upload_filename)."""
    suffix = Path(filename).suffix.lower()
    normalized = normalize_mime_type(mime_type)

    if normalized is not None:
        if normalized not in _ALLOWED_MIME_TYPES:
            return None, "audio"
        upload_suffix = suffix if suffix in _EXTENSION_TO_MIME else _MIME_TO_EXTENSION[normalized]
        # Avoid forwarding raw filenames that may contain phone numbers or user metadata.
        return normalized, f"voice_note{upload_suffix}"

    if suffix in _EXTENSION_TO_MIME:
        return _EXTENSION_TO_MIME[suffix], f"voice_note{suffix}"

    return None, "audio"


class SarvamSpeechToText:
    """Sarvam AI REST Speech-to-Text client (default model: saaras:v4, mode: codemix)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        language_code: str = "hi-IN",
        mode: str = "codemix",
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        if is_missing_or_placeholder(api_key):
            raise STTConfigurationError(
                "STT_API_KEY is missing or still a placeholder. Set it in .env or environment."
            )
        if is_missing_or_placeholder(base_url):
            raise STTConfigurationError(
                "STT_BASE_URL is missing or still a placeholder. Set it in .env or environment."
            )
        if is_missing_or_placeholder(model):
            raise STTConfigurationError(
                "STT_MODEL is missing or still a placeholder. Set it in .env or environment."
            )

        self.api_key = api_key.strip()
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.language_code = language_code.strip() or "hi-IN"
        self.mode = mode.strip() or "codemix"
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    def transcribe_file(
        self, audio_path: Path, *, mime_type: str | None = None
    ) -> TranscriptionResult:
        path = Path(audio_path)
        if not path.is_file():
            return TranscriptionResult(
                ok=False,
                error_reason="audio_file_not_found",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )
        try:
            audio_bytes = path.read_bytes()
        except OSError:
            return TranscriptionResult(
                ok=False,
                error_reason="audio_file_unreadable",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )
        return self.transcribe_bytes(audio_bytes, filename=path.name, mime_type=mime_type)

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "audio.ogg",
        mime_type: str | None = None,
    ) -> TranscriptionResult:
        if not audio_bytes:
            return TranscriptionResult(
                ok=False,
                error_reason="empty_audio",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )

        resolved_mime, safe_filename = resolve_audio_mime_and_filename(filename, mime_type)
        if resolved_mime is None:
            return TranscriptionResult(
                ok=False,
                error_reason="unsupported_audio_format",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )

        headers = {"api-subscription-key": self.api_key}
        form_data = {
            "model": self.model,
            "language_code": self.language_code,
            "mode": self.mode,
        }
        files = {"file": (safe_filename, audio_bytes, resolved_mime)}

        max_attempts = 3
        response: httpx.Response | None = None
        try:
            for attempt in range(max_attempts):
                if self._http_client is not None:
                    response = self._http_client.post(
                        self.base_url,
                        headers=headers,
                        data=form_data,
                        files=files,
                        timeout=self.timeout_seconds,
                    )
                else:
                    with httpx.Client(timeout=self.timeout_seconds) as client:
                        response = client.post(
                            self.base_url,
                            headers=headers,
                            data=form_data,
                            files=files,
                        )
                if (
                    response.status_code in _RETRYABLE_STATUS_CODES
                    and attempt < max_attempts - 1
                ):
                    time.sleep(0.5 * (2**attempt))
                    continue
                break
        except httpx.HTTPError:
            return TranscriptionResult(
                ok=False,
                error_reason="stt_request_failed",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )

        assert response is not None
        if response.status_code >= 400:
            return TranscriptionResult(
                ok=False,
                error_reason=f"stt_http_{response.status_code}",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )

        try:
            body = response.json()
        except ValueError:
            return TranscriptionResult(
                ok=False,
                error_reason="stt_invalid_json",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )

        if not isinstance(body, dict):
            return TranscriptionResult(
                ok=False,
                error_reason="stt_invalid_payload",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )

        raw_transcript = body.get("transcript")
        if not isinstance(raw_transcript, str) or not raw_transcript.strip():
            return TranscriptionResult(
                ok=False,
                error_reason="empty_transcript",
                user_message=REPEAT_AUDIO_MESSAGE_HI,
            )

        raw_lang = body.get("language_code")
        detected_lang = raw_lang.strip() if isinstance(raw_lang, str) and raw_lang.strip() else None
        return TranscriptionResult(
            ok=True,
            transcript=raw_transcript.strip(),
            language_code=detected_lang or self.language_code,
        )


def create_sarvam_stt_from_env(env_path: Path | None = None) -> SarvamSpeechToText:
    """Create a SarvamSpeechToText client from .env / environment variables."""
    load_dotenv(env_path)
    return SarvamSpeechToText(
        api_key=os.environ.get("STT_API_KEY", ""),
        base_url=os.environ.get("STT_BASE_URL", ""),
        model=os.environ.get("STT_MODEL", ""),
        language_code=os.environ.get("STT_LANGUAGE_CODE", "hi-IN"),
        mode=os.environ.get("STT_MODE", "codemix"),
    )

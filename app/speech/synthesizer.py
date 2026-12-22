"""Replaceable text-to-speech interface and Sarvam AI Bulbul REST implementation."""

from __future__ import annotations

import base64
import binascii
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from app.config import is_missing_or_placeholder, load_dotenv

_RETRYABLE_STATUS_CODES = {429, 503}
_VALID_OPUS_SAMPLE_RATES = {8000, 16000, 24000, 48000}
_MAX_TTS_CHARS = 2500

_CODEC_META: dict[str, tuple[str, str]] = {
    "opus": ("audio/ogg", ".ogg"),
    "mp3": ("audio/mpeg", ".mp3"),
    "wav": ("audio/wav", ".wav"),
    "aac": ("audio/aac", ".aac"),
    "flac": ("audio/flac", ".flac"),
}


class TTSConfigurationError(RuntimeError):
    """Raised when required text-to-speech environment variables are missing or invalid."""


@dataclass(frozen=True)
class SynthesisResult:
    """Provider-agnostic result returned by any TextToSpeechProvider."""

    ok: bool
    audio_bytes: bytes | None = None
    mime_type: str | None = None
    extension: str | None = None
    error_reason: str | None = None


class TextToSpeechProvider(Protocol):
    """Replaceable interface for text-to-speech synthesis providers."""

    def synthesize(self, text: str) -> SynthesisResult: ...


class SarvamTextToSpeech:
    """Sarvam AI REST Text-to-Speech client (default: bulbul:v3, OGG-wrapped Opus @ 16 kHz)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str = "bulbul:v3",
        speaker: str = "shubh",
        language_code: str = "hi-IN",
        codec: str = "opus",
        sample_rate: int = 16000,
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        if is_missing_or_placeholder(api_key):
            raise TTSConfigurationError(
                "TTS_API_KEY is missing or still a placeholder. Set it in .env or environment."
            )
        if is_missing_or_placeholder(base_url):
            raise TTSConfigurationError(
                "TTS_BASE_URL is missing or still a placeholder. Set it in .env or environment."
            )
        if is_missing_or_placeholder(model):
            raise TTSConfigurationError(
                "TTS_MODEL is missing or still a placeholder. Set it in .env or environment."
            )
        normalized_codec = codec.strip().lower()
        if normalized_codec not in _CODEC_META:
            raise TTSConfigurationError(f"Unsupported TTS_CODEC: {codec!r}")
        if normalized_codec == "opus" and sample_rate not in _VALID_OPUS_SAMPLE_RATES:
            raise TTSConfigurationError(
                f"TTS_SAMPLE_RATE for opus must be one of {sorted(_VALID_OPUS_SAMPLE_RATES)}, "
                f"got {sample_rate}."
            )

        self.api_key = api_key.strip()
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.speaker = speaker.strip() or "shubh"
        self.language_code = language_code.strip() or "hi-IN"
        self.codec = normalized_codec
        self.sample_rate = sample_rate
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    def synthesize(self, text: str) -> SynthesisResult:
        cleaned = text.strip()
        if not cleaned:
            return SynthesisResult(ok=False, error_reason="empty_text")

        # Sarvam REST TTS accepts up to 2,500 chars per request; truncate safely if needed.
        if len(cleaned) > _MAX_TTS_CHARS:
            cleaned = cleaned[:_MAX_TTS_CHARS]

        headers = {
            "api-subscription-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "text": cleaned,
            "target_language_code": self.language_code,
            "model": self.model,
            "speaker": self.speaker,
            "output_audio_codec": self.codec,
            "speech_sample_rate": self.sample_rate,
        }

        max_attempts = 3
        response: httpx.Response | None = None
        try:
            for attempt in range(max_attempts):
                if self._http_client is not None:
                    response = self._http_client.post(
                        self.base_url,
                        headers=headers,
                        json=payload,
                        timeout=self.timeout_seconds,
                    )
                else:
                    with httpx.Client(timeout=self.timeout_seconds) as client:
                        response = client.post(
                            self.base_url,
                            headers=headers,
                            json=payload,
                        )
                if (
                    response.status_code in _RETRYABLE_STATUS_CODES
                    and attempt < max_attempts - 1
                ):
                    time.sleep(0.5 * (2**attempt))
                    continue
                break
        except httpx.HTTPError:
            return SynthesisResult(ok=False, error_reason="tts_request_failed")

        assert response is not None
        if response.status_code >= 400:
            return SynthesisResult(ok=False, error_reason=f"tts_http_{response.status_code}")

        try:
            body = response.json()
        except ValueError:
            return SynthesisResult(ok=False, error_reason="tts_invalid_json")

        audios = body.get("audios") if isinstance(body, dict) else None
        if not isinstance(audios, list) or not audios or not isinstance(audios[0], str):
            return SynthesisResult(ok=False, error_reason="tts_missing_audio")

        try:
            audio_bytes = base64.b64decode(audios[0], validate=True)
        except (binascii.Error, ValueError):
            return SynthesisResult(ok=False, error_reason="tts_invalid_base64")

        if not audio_bytes:
            return SynthesisResult(ok=False, error_reason="tts_empty_audio")

        mime_type, ext = _CODEC_META[self.codec]
        return SynthesisResult(
            ok=True,
            audio_bytes=audio_bytes,
            mime_type=mime_type,
            extension=ext,
        )


def is_voice_replies_enabled(env_path: Path | None = None) -> bool:
    load_dotenv(env_path)
    return os.environ.get("ENABLE_VOICE_REPLIES", "").strip().lower() in ("true", "1", "yes")


def create_sarvam_tts_from_env(env_path: Path | None = None) -> SarvamTextToSpeech:
    """Create a SarvamTextToSpeech client from .env / environment variables."""
    load_dotenv(env_path)
    raw_rate = os.environ.get("TTS_SAMPLE_RATE", "16000").strip()
    try:
        sample_rate = int(raw_rate)
    except ValueError as exc:
        raise TTSConfigurationError(f"Invalid TTS_SAMPLE_RATE: {raw_rate!r}") from exc

    return SarvamTextToSpeech(
        api_key=os.environ.get("TTS_API_KEY", ""),
        base_url=os.environ.get("TTS_BASE_URL", ""),
        model=os.environ.get("TTS_MODEL", "bulbul:v3"),
        speaker=os.environ.get("TTS_SPEAKER", "shubh"),
        language_code=os.environ.get("TTS_LANGUAGE_CODE", "hi-IN"),
        codec=os.environ.get("TTS_CODEC", "opus"),
        sample_rate=sample_rate,
    )

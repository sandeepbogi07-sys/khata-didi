"""Temporary audio handling that guarantees deletion after transcription."""

from __future__ import annotations

import tempfile
from pathlib import Path

from app.speech.transcriber import SpeechToTextProvider, TranscriptionResult


def transcribe_and_delete_file(
    audio_path: str | Path,
    provider: SpeechToTextProvider,
    *,
    mime_type: str | None = None,
) -> TranscriptionResult:
    """Transcribe a temporary audio file and always delete it afterwards, even on error."""
    path = Path(audio_path)
    try:
        return provider.transcribe_file(path, mime_type=mime_type)
    finally:
        path.unlink(missing_ok=True)


def transcribe_and_delete_bytes(
    audio_bytes: bytes,
    provider: SpeechToTextProvider,
    *,
    suffix: str = ".ogg",
    mime_type: str | None = "audio/ogg",
) -> TranscriptionResult:
    """Write audio bytes to a temporary file, transcribe, and always delete the temp file."""
    safe_suffix = suffix if suffix.startswith(".") else f".{suffix}"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=safe_suffix) as tmp_file:
            tmp_file.write(audio_bytes)
            tmp_path = Path(tmp_file.name)
        return provider.transcribe_file(tmp_path, mime_type=mime_type)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

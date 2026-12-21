"""Manual helper to test live Sarvam Speech-to-Text on a local audio file.

Usage:
    .venv\\Scripts\\python.exe scripts/try_stt.py path/to/sample.ogg
    .venv\\Scripts\\python.exe scripts/try_stt.py path/to/sample.ogg --extract

Your original input file is never deleted (a temporary copy is created and deleted).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import load_settings, today_ist
from app.extraction.consent import grant_consent
from app.extraction.conversation import handle_message
from app.extraction.llm_client import LLMConfigurationError, create_llm_client_from_settings
from app.ledger.db import init_db
from app.speech.audio_cleanup import transcribe_and_delete_bytes
from app.speech.transcriber import STTConfigurationError, create_sarvam_stt_from_env


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Test Sarvam STT on a local audio file.")
    parser.add_argument("audio_file", help="Path to a local .ogg/.opus/.wav/.mp3 audio file.")
    parser.add_argument(
        "--extract",
        action="store_true",
        help="Also run the transcript through the live LLM extractor using a temporary DB.",
    )
    args = parser.parse_args(argv[1:])

    input_path = Path(args.audio_file)
    if not input_path.is_file():
        print(f"Audio file not found: {input_path}", file=sys.stderr)
        return 1

    try:
        stt = create_sarvam_stt_from_env()
    except STTConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        print(
            "Copy .env.example to .env and set STT_BASE_URL, STT_MODEL, and STT_API_KEY.",
            file=sys.stderr,
        )
        return 1

    audio_bytes = input_path.read_bytes()
    result = transcribe_and_delete_bytes(
        audio_bytes,
        stt,
        suffix=input_path.suffix or ".ogg",
        mime_type=None,
    )
    print(
        json.dumps(
            {
                "ok": result.ok,
                "transcript": result.transcript,
                "language_code": result.language_code,
                "error_reason": result.error_reason,
                "user_message": result.user_message,
            },
            ensure_ascii=False,
            indent=2,
        )
    )

    if not result.ok or not args.extract or not result.transcript:
        return 0 if result.ok else 1

    try:
        llm_client = create_llm_client_from_settings(load_settings())
    except LLMConfigurationError as exc:
        print(f"LLM configuration error: {exc}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "try_stt.db"
        init_db(db_path)
        grant_consent(db_path, "try-stt-user")
        response = handle_message(
            db_path=db_path,
            llm_client=llm_client,
            user_id="try-stt-user",
            message=result.transcript,
            reference_date=today_ist(),
        )
        print("\nExtraction result:")
        print(json.dumps(response.model_dump(mode="json"), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

"""Manual helper to test Sarvam Text-to-Speech locally.

Usage:
    .venv\\Scripts\\python.exe scripts/try_tts.py "Save ho gaya. Aaj ki bikri 800 rupaye."
    .venv\\Scripts\\python.exe scripts/try_tts.py "Namaste didi" --out audio/eval/reply.ogg
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.speech.synthesizer import TTSConfigurationError, create_sarvam_tts_from_env


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Test Sarvam TTS on a short Hindi/Hinglish line.")
    parser.add_argument("text", help="Short Hindi/Hinglish message to synthesize.")
    parser.add_argument("--out", default="audio/eval/tts_test.ogg", help="Output audio path.")
    args = parser.parse_args(argv[1:])

    try:
        tts = create_sarvam_tts_from_env()
    except TTSConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    result = tts.synthesize(args.text)
    if not result.ok or not result.audio_bytes:
        print(f"TTS failed: {result.error_reason}", file=sys.stderr)
        return 1

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(result.audio_bytes)
    print(f"Wrote {len(result.audio_bytes)} bytes ({result.mime_type}) to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

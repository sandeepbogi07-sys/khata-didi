"""Manual helper to test live LLM extraction against a temporary SQLite database.

Usage:
    .venv\\Scripts\\python.exe scripts/try_live.py
    .venv\\Scripts\\python.exe scripts/try_live.py "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki."
"""

from __future__ import annotations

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
from app.extraction.llm_client import (
    LLMConfigurationError,
    LLMRequestError,
    create_llm_client_from_settings,
)
from app.ledger.db import init_db

DEFAULT_SAMPLES = [
    "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki.",
    "Kal baarah tiffin aath sau ke bike, dedh sau ki sabzi li.",
    "10 tiffin 700 ke bike, baaki 2 tiffin bache hain.",
    "Ramesh ko 500 ka tiffin udhaar diya, abhi paise nahi mile.",
    "Ramesh ko 500 ka maal diya, 200 mil gaye, baaki udhaar.",
    "Aaj 12 tiffin bike 800 aaye, aur sabzi li.",
]


def main(argv: list[str]) -> int:
    sentences = argv[1:] if len(argv) > 1 else DEFAULT_SAMPLES
    settings = load_settings()

    try:
        llm_client = create_llm_client_from_settings(settings)
    except LLMConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        print("Copy .env.example to .env and set LLM_BASE_URL, LLM_MODEL, and LLM_API_KEY.", file=sys.stderr)
        return 1

    ref_date = today_ist()
    print(f"Using model={settings.llm_model} reference_date={ref_date.isoformat()} (temporary DB)\n")

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "try_live.db"
        init_db(db_path)

        for idx, sentence in enumerate(sentences, start=1):
            user_id = f"try-live-{idx}"
            grant_consent(db_path, user_id)
            print(f"[{idx}] Input: {sentence}")
            try:
                response = handle_message(
                    db_path=db_path,
                    llm_client=llm_client,
                    user_id=user_id,
                    message=sentence,
                    reference_date=ref_date,
                )
                print(json.dumps(response.model_dump(mode="json"), ensure_ascii=False, indent=2))
            except LLMRequestError as exc:
                print(f"ERROR: {exc}")
            print()

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

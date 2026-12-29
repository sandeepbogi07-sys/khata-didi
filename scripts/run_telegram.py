"""Run Khata Didi as a live Telegram Bot using long-polling (no webhook or tunnel needed).

Setup (takes 30 seconds):
  1. Open Telegram, message @BotFather -> /newbot -> copy the token.
  2. Put TELEGRAM_BOT_TOKEN=<token> in your local .env (never commit or paste in chat).
  3. Run: .venv\\Scripts\\python.exe scripts/run_telegram.py
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.channels.telegram import (
    TelegramAPIError,
    TelegramConfigurationError,
    create_telegram_client_from_env,
    process_telegram_update,
)
from app.config import is_missing_or_placeholder, load_settings, resolve_sqlite_path
from app.extraction.llm_client import LLMConfigurationError, create_llm_client_from_settings
from app.ledger.db import init_db
from app.speech.synthesizer import (
    TTSConfigurationError,
    create_sarvam_tts_from_env,
    is_voice_replies_enabled,
)
from app.speech.transcriber import STTConfigurationError, create_sarvam_stt_from_env


def main() -> int:
    settings = load_settings()
    hmac_secret = os.environ.get("USER_ID_HMAC_SECRET", "")
    if is_missing_or_placeholder(hmac_secret):
        print("Configuration error: USER_ID_HMAC_SECRET is missing or placeholder in .env.", file=sys.stderr)
        return 1

    try:
        tg = create_telegram_client_from_env()
        llm = create_llm_client_from_settings(settings)
    except (TelegramConfigurationError, LLMConfigurationError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    try:
        stt = create_sarvam_stt_from_env()
        stt_status = f"enabled ({stt.model}, {stt.mode})"
    except STTConfigurationError:
        stt = None
        stt_status = "disabled (STT_API_KEY missing)"

    tts = None
    tts_status = "disabled"
    if is_voice_replies_enabled():
        try:
            tts = create_sarvam_tts_from_env()
            tts_status = f"enabled ({tts.model})"
        except TTSConfigurationError:
            tts_status = "disabled (TTS config missing)"

    db_path = Path(resolve_sqlite_path(settings.database_url))
    init_db(db_path)

    print("Khata Didi Telegram Bot is LIVE (long-polling, no tunnel needed).")
    print(f"  LLM: {settings.llm_model}")
    print(f"  STT: {stt_status}")
    print(f"  TTS: {tts_status}")
    print("Open your bot in Telegram, send /start, and press Ctrl+C to stop.\n")

    offset: int | None = None
    try:
        while True:
            try:
                updates = tg.get_updates(offset=offset, timeout=25)
            except TelegramAPIError as exc:
                print(f"[poll retry] {exc}", file=sys.stderr)
                time.sleep(2.0)
                continue

            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                handled = process_telegram_update(
                    update,
                    db_path=db_path,
                    hmac_secret=hmac_secret,
                    tg_client=tg,
                    stt_provider=stt,
                    llm_client=llm,
                    tts_provider=tts,
                )
                if handled:
                    print("[ok] processed incoming message (content not logged for privacy)")
    except KeyboardInterrupt:
        print("\nStopped Telegram bot.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

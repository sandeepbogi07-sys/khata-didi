"""Telegram Bot API fallback channel (long-polling, no webhook or tunnel required)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol

import httpx

from app.channels.dedup import mark_message_if_new
from app.channels.processor import (
    PROCESSING_ERROR_MESSAGE_HI,
    UNSUPPORTED_MESSAGE_HI,
    format_whatsapp_reply,
    get_user_lock,
)
from app.config import is_missing_or_placeholder, load_dotenv, today_ist
from app.extraction.consent import CONSENT_PROMPT_HI, has_consent, mark_consent_prompted
from app.extraction.conversation import handle_message
from app.extraction.llm_client import LLMClient
from app.speech.audio_cleanup import transcribe_and_delete_bytes
from app.speech.synthesizer import TextToSpeechProvider
from app.speech.transcriber import (
    AUDIO_TOO_LONG_MESSAGE_HI,
    MAX_AUDIO_DURATION_SECONDS,
    REPEAT_AUDIO_MESSAGE_HI,
    SpeechToTextProvider,
)

logger = logging.getLogger(__name__)

_TELEGRAM_HELP_HI = (
    "Namaste! Aap mujhe text ya voice note (30 second tak) bhej sakte hain.\n"
    'Jaise: "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki."\n'
    "Commands: summary, passport, scheme, mudra, band karo, delete my data"
)


class TelegramConfigurationError(RuntimeError):
    """Raised when TELEGRAM_BOT_TOKEN or USER_ID_HMAC_SECRET is missing or placeholder."""


class TelegramAPIError(RuntimeError):
    """Raised when a Telegram Bot API call fails (never includes bot token or chat text)."""


@dataclass(frozen=True)
class TelegramDownloadedFile:
    data: bytes
    file_path: str


class TelegramClient(Protocol):
    def get_updates(self, *, offset: int | None = None, timeout: int = 25) -> list[dict[str, Any]]: ...

    def send_text(self, chat_id: int | str, text: str) -> None: ...

    def download_file(self, file_id: str) -> TelegramDownloadedFile: ...

    def send_document(
        self, chat_id: int | str, data: bytes, *, filename: str, caption: str | None = None
    ) -> None: ...

    def send_voice(
        self, chat_id: int | str, data: bytes, *, filename: str = "reply.ogg"
    ) -> None: ...


def hash_telegram_user_id(chat_id: int | str, hmac_secret: str) -> str:
    """Hash a Telegram chat/user ID with HMAC-SHA256 so raw IDs are never stored or logged."""
    if is_missing_or_placeholder(hmac_secret):
        raise TelegramConfigurationError(
            "USER_ID_HMAC_SECRET is missing or still a placeholder. Set it in .env."
        )
    digest = hmac.new(
        hmac_secret.strip().encode("utf-8"),
        str(chat_id).strip().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"tg_{digest}"


class BotAPITelegramClient:
    """Official Telegram Bot API client using httpx (no extra dependencies)."""

    def __init__(
        self,
        *,
        bot_token: str,
        timeout_seconds: float = 35.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        if is_missing_or_placeholder(bot_token):
            raise TelegramConfigurationError(
                "TELEGRAM_BOT_TOKEN is missing or still a placeholder. Set it in .env."
            )
        self.bot_token = bot_token.strip()
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    @property
    def _api_base(self) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}"

    @property
    def _file_base(self) -> str:
        return f"https://api.telegram.org/file/bot{self.bot_token}"

    def _post(
        self,
        method: str,
        *,
        json_body: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        url = f"{self._api_base}/{method}"
        eff_timeout = timeout if timeout is not None else self.timeout_seconds
        try:
            if self._http_client is not None:
                resp = self._http_client.post(
                    url, json=json_body, data=data, files=files, timeout=eff_timeout
                )
            else:
                with httpx.Client(timeout=eff_timeout) as client:
                    resp = client.post(url, json=json_body, data=data, files=files)
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            # Never embed URL (contains bot token) in exception text.
            raise TelegramAPIError(f"Telegram {method} failed ({type(exc).__name__}).") from exc
        if not isinstance(body, dict) or not body.get("ok"):
            raise TelegramAPIError(f"Telegram {method} returned ok=false.")
        return body

    def get_updates(self, *, offset: int | None = None, timeout: int = 25) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        body = self._post("getUpdates", json_body=payload, timeout=float(timeout + 10))
        result = body.get("result")
        return result if isinstance(result, list) else []

    def send_text(self, chat_id: int | str, text: str) -> None:
        self._post("sendMessage", json_body={"chat_id": chat_id, "text": text})

    def download_file(self, file_id: str) -> TelegramDownloadedFile:
        meta = self._post("getFile", json_body={"file_id": file_id})
        result = meta.get("result")
        file_path = result.get("file_path") if isinstance(result, dict) else None
        if not isinstance(file_path, str) or not file_path.strip():
            raise TelegramAPIError("Telegram getFile missing file_path.")
        url = f"{self._file_base}/{file_path.lstrip('/')}"
        try:
            if self._http_client is not None:
                resp = self._http_client.get(url, timeout=self.timeout_seconds)
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    resp = client.get(url)
            resp.raise_for_status()
            return TelegramDownloadedFile(data=resp.content, file_path=file_path)
        except httpx.HTTPError as exc:
            raise TelegramAPIError(f"Telegram file download failed ({type(exc).__name__}).") from exc

    def send_document(
        self, chat_id: int | str, data: bytes, *, filename: str, caption: str | None = None
    ) -> None:
        form: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            form["caption"] = caption
        files = {"document": (Path(filename).name or "document.pdf", data, "application/pdf")}
        self._post("sendDocument", data=form, files=files)

    def send_voice(
        self, chat_id: int | str, data: bytes, *, filename: str = "reply.ogg"
    ) -> None:
        form = {"chat_id": str(chat_id)}
        files = {"voice": (Path(filename).name or "reply.ogg", data, "audio/ogg")}
        self._post("sendVoice", data=form, files=files)


def _safe_send_text(tg: TelegramClient, chat_id: int | str, text: str) -> None:
    try:
        tg.send_text(chat_id, text)
    except Exception as exc:
        logger.warning("Failed to send Telegram reply (%s).", type(exc).__name__)


def _safe_send_document(
    tg: TelegramClient, chat_id: int | str, doc_path: str, caption: str | None = None
) -> None:
    try:
        path = Path(doc_path)
        if not path.is_file():
            return
        tg.send_document(chat_id, path.read_bytes(), filename=path.name, caption=caption)
    except Exception as exc:
        logger.warning("Failed to send Telegram document (%s).", type(exc).__name__)


def _safe_send_voice(
    tg: TelegramClient, tts: TextToSpeechProvider, chat_id: int | str, text: str
) -> None:
    try:
        synth = tts.synthesize(text)
        if not synth.ok or not synth.audio_bytes or synth.extension != ".ogg":
            return
        tg.send_voice(chat_id, synth.audio_bytes, filename="reply.ogg")
    except Exception as exc:
        logger.warning("Failed to send optional Telegram voice reply (%s).", type(exc).__name__)


def process_telegram_update(
    update: dict[str, Any],
    *,
    db_path: Path,
    hmac_secret: str,
    tg_client: TelegramClient,
    stt_provider: SpeechToTextProvider | None,
    llm_client: LLMClient,
    tts_provider: TextToSpeechProvider | None = None,
    reference_date: date | None = None,
    output_dir: str | Path | None = None,
) -> bool:
    """Process one Telegram Update object safely. Returns True if a message was handled."""
    msg = update.get("message")
    if not isinstance(msg, dict):
        return False

    chat = msg.get("chat")
    chat_id = chat.get("id") if isinstance(chat, dict) else None
    msg_id = msg.get("message_id")
    if chat_id is None or msg_id is None:
        return False

    user_id = hash_telegram_user_id(chat_id, hmac_secret)
    dedup_key = f"tg:{hashlib.sha256(str(chat_id).encode('utf-8')).hexdigest()[:16]}:{msg_id}"

    with get_user_lock(user_id):
        if not mark_message_if_new(db_path, dedup_key):
            return False

        try:
            heard_transcript: str | None = None
            is_voice_input = False

            if isinstance(msg.get("text"), str):
                text_to_process = msg["text"].strip()
                if not text_to_process:
                    _safe_send_text(tg_client, chat_id, UNSUPPORTED_MESSAGE_HI)
                    return True
                if text_to_process.lower().startswith("/start"):
                    if not has_consent(db_path, user_id):
                        mark_consent_prompted(db_path, user_id)
                        _safe_send_text(tg_client, chat_id, CONSENT_PROMPT_HI)
                    else:
                        _safe_send_text(tg_client, chat_id, _TELEGRAM_HELP_HI)
                    return True
                if text_to_process.lower().startswith("/help"):
                    _safe_send_text(tg_client, chat_id, _TELEGRAM_HELP_HI)
                    return True
            elif isinstance(msg.get("voice"), dict) or isinstance(msg.get("audio"), dict):
                is_voice_input = True
                if not has_consent(db_path, user_id):
                    mark_consent_prompted(db_path, user_id)
                    _safe_send_text(tg_client, chat_id, CONSENT_PROMPT_HI)
                    return True
                if stt_provider is None:
                    _safe_send_text(tg_client, chat_id, REPEAT_AUDIO_MESSAGE_HI)
                    return True

                media_obj = msg.get("voice") if isinstance(msg.get("voice"), dict) else msg.get("audio")
                assert isinstance(media_obj, dict)
                duration = media_obj.get("duration")
                if isinstance(duration, (int, float)) and duration > MAX_AUDIO_DURATION_SECONDS:
                    _safe_send_text(tg_client, chat_id, AUDIO_TOO_LONG_MESSAGE_HI)
                    return True
                file_id = media_obj.get("file_id")
                if not isinstance(file_id, str) or not file_id.strip():
                    _safe_send_text(tg_client, chat_id, REPEAT_AUDIO_MESSAGE_HI)
                    return True
                downloaded = tg_client.download_file(file_id)
                suffix = Path(downloaded.file_path).suffix.lower() or ".ogg"
                if suffix == ".oga":
                    suffix = ".ogg"
                mime_type = media_obj.get("mime_type")
                stt_res = transcribe_and_delete_bytes(
                    downloaded.data,
                    stt_provider,
                    suffix=suffix,
                    mime_type=mime_type if isinstance(mime_type, str) else "audio/ogg",
                )
                if not stt_res.ok or not stt_res.transcript:
                    print(f"[stt] failed reason={stt_res.error_reason}")
                    _safe_send_text(
                        tg_client,
                        chat_id,
                        stt_res.user_message or REPEAT_AUDIO_MESSAGE_HI,
                    )
                    return True
                heard_transcript = stt_res.transcript
                text_to_process = stt_res.transcript
            else:
                _safe_send_text(tg_client, chat_id, UNSUPPORTED_MESSAGE_HI)
                return True

            response = handle_message(
                db_path=db_path,
                llm_client=llm_client,
                user_id=user_id,
                message=text_to_process,
                reference_date=reference_date if reference_date is not None else today_ist(),
                output_dir=output_dir,
            )
            reply = format_whatsapp_reply(response, heard_transcript=heard_transcript)
            # Always send text first so exact amounts stay readable.
            _safe_send_text(tg_client, chat_id, reply)
            if response.document_path:
                _safe_send_document(
                    tg_client,
                    chat_id,
                    response.document_path,
                    caption="Business Passport (self-reported)",
                )
            if tts_provider is not None and is_voice_input:
                _safe_send_voice(tg_client, tts_provider, chat_id, reply)
            return True
        except Exception as exc:
            logger.warning("Telegram message processing failed (%s).", type(exc).__name__)
            _safe_send_text(tg_client, chat_id, PROCESSING_ERROR_MESSAGE_HI)
            return True


def create_telegram_client_from_env(env_path: Path | None = None) -> BotAPITelegramClient:
    load_dotenv(env_path)
    return BotAPITelegramClient(bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""))

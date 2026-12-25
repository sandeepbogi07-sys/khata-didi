"""Background processor for incoming WhatsApp webhook events."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from app.channels.dedup import mark_message_if_new
from app.channels.security import hash_sender_id
from app.channels.whatsapp_client import WhatsAppClient
from app.config import today_ist
from app.extraction.consent import CONSENT_PROMPT_HI, has_consent, mark_consent_prompted
from app.extraction.conversation import MessageResponse, handle_message
from app.extraction.llm_client import LLMClient
from app.ledger.models import LedgerEntry, decimal_to_json_number
from app.speech.audio_cleanup import transcribe_and_delete_bytes
from app.speech.synthesizer import TextToSpeechProvider
from app.speech.transcriber import (
    REPEAT_AUDIO_MESSAGE_HI,
    SpeechToTextProvider,
    normalize_mime_type,
)

logger = logging.getLogger(__name__)

PROCESSING_ERROR_MESSAGE_HI = (
    "Maaf kijiye, message process karne mein dikkat aayi. Please dobara bhejein."
)
UNSUPPORTED_MESSAGE_HI = (
    "Abhi main sirf text ya voice note (30 second tak) samajh sakti hoon. "
    "Please likhkar ya bolkar bhejein."
)

_MIME_TO_SUFFIX = {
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

_USER_LOCKS_GUARD = threading.Lock()
_USER_LOCKS: dict[str, threading.Lock] = {}


def get_user_lock(user_id: str) -> threading.Lock:
    """Return a stable per-user Lock so messages from one user never race on drafts."""
    with _USER_LOCKS_GUARD:
        lock = _USER_LOCKS.get(user_id)
        if lock is None:
            lock = threading.Lock()
            _USER_LOCKS[user_id] = lock
        return lock


@dataclass(frozen=True)
class IncomingWhatsAppMessage:
    """Parsed inbound message event (sender_phone stays only in memory for outbound reply)."""

    message_id: str
    sender_phone: str
    msg_type: str
    text_body: str | None = None
    media_id: str | None = None
    media_mime_type: str | None = None


def parse_webhook_messages(payload: dict[str, Any]) -> list[IncomingWhatsAppMessage]:
    """Extract inbound messages from a Meta WhatsApp webhook payload, ignoring status events."""
    parsed: list[IncomingWhatsAppMessage] = []
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return parsed

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            messages = value.get("messages")
            if not isinstance(messages, list):
                continue
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id")
                sender = msg.get("from")
                msg_type = msg.get("type")
                if (
                    not isinstance(msg_id, str)
                    or not msg_id.strip()
                    or not isinstance(sender, str)
                    or not sender.strip()
                    or not isinstance(msg_type, str)
                    or not msg_type.strip()
                ):
                    continue

                if msg_type == "text":
                    text_obj = msg.get("text")
                    body = text_obj.get("body") if isinstance(text_obj, dict) else None
                    parsed.append(
                        IncomingWhatsAppMessage(
                            message_id=msg_id.strip(),
                            sender_phone=sender.strip(),
                            msg_type="text",
                            text_body=body if isinstance(body, str) else "",
                        )
                    )
                elif msg_type == "audio":
                    audio_obj = msg.get("audio")
                    media_id = audio_obj.get("id") if isinstance(audio_obj, dict) else None
                    mime_type = audio_obj.get("mime_type") if isinstance(audio_obj, dict) else None
                    parsed.append(
                        IncomingWhatsAppMessage(
                            message_id=msg_id.strip(),
                            sender_phone=sender.strip(),
                            msg_type="audio",
                            media_id=media_id if isinstance(media_id, str) else None,
                            media_mime_type=mime_type if isinstance(mime_type, str) else None,
                        )
                    )
                else:
                    parsed.append(
                        IncomingWhatsAppMessage(
                            message_id=msg_id.strip(),
                            sender_phone=sender.strip(),
                            msg_type=msg_type.strip(),
                        )
                    )
    return parsed


def _format_entry_hi(entry: LedgerEntry) -> str:
    label = "Bikri" if entry.type == "sale" else "Kharcha"
    qty = f" x{entry.quantity}" if entry.quantity is not None else ""
    amt = decimal_to_json_number(entry.amount_inr)
    return f"- {entry.date.isoformat()} | {label} | {entry.item}{qty} | ₹{amt}"


def _extract_notice_lines(reply_text: str) -> list[str]:
    return [
        line.strip()
        for line in reply_text.splitlines()
        if "udhaar" in line.lower() or "supported nahi" in line.lower()
    ]


def format_whatsapp_reply(
    response: MessageResponse,
    *,
    heard_transcript: str | None = None,
) -> str:
    """Format a simple Hindi/Hinglish WhatsApp reply, showing what was heard for voice notes."""
    parts: list[str] = []
    if heard_transcript is not None:
        parts.append(f'Maine suna: "{heard_transcript}"')

    if response.status == "awaiting_confirmation":
        notices = _extract_notice_lines(response.reply)
        if notices:
            parts.append("\n".join(notices))
        entry_lines = "\n".join(_format_entry_hi(e) for e in response.pending_entries)
        parts.append(
            "Kripya jaanch lein:\n"
            f"{entry_lines}\n"
            'Sahi ho to "haan" likhein ya bolein. Badalna ho to seedha batayein, '
            'ya hatane ke liye "nahi" likhein.'
        )
    elif response.status == "saved" and response.daily_totals is not None:
        totals = response.daily_totals
        sales = decimal_to_json_number(totals.total_sales_inr)
        expenses = decimal_to_json_number(totals.total_expenses_inr)
        net = decimal_to_json_number(totals.net_inr)
        parts.append(
            f"Save ho gaya ({len(response.saved_entries)} entry).\n"
            f"{totals.date.isoformat()} ka hisaab: Bikri ₹{sales}, Kharcha ₹{expenses}, Bachat ₹{net}."
        )
    else:
        parts.append(response.reply)

    return "\n\n".join(parts)


def _safe_send(wa_client: WhatsAppClient, to_phone: str, text: str) -> None:
    try:
        wa_client.send_text(to_phone, text)
    except Exception as exc:
        logger.warning("Failed to send outbound WhatsApp reply (%s).", type(exc).__name__)


def _safe_send_document(
    wa_client: WhatsAppClient, to_phone: str, doc_path: str, caption: str | None = None
) -> None:
    try:
        path = Path(doc_path)
        if not path.is_file():
            return
        media_id = wa_client.upload_media(
            path.read_bytes(),
            mime_type="application/pdf",
            filename=path.name,
        )
        wa_client.send_document(to_phone, media_id, filename=path.name, caption=caption)
    except Exception as exc:
        logger.warning("Failed to send WhatsApp document (%s).", type(exc).__name__)


def _safe_send_voice_reply(
    wa_client: WhatsAppClient,
    tts_provider: TextToSpeechProvider,
    to_phone: str,
    text: str,
) -> None:
    try:
        synth = tts_provider.synthesize(text)
        if not synth.ok or not synth.audio_bytes or not synth.mime_type:
            return
        ext = synth.extension or ".ogg"
        media_id = wa_client.upload_media(
            synth.audio_bytes,
            mime_type=synth.mime_type,
            filename=f"reply{ext}",
        )
        wa_client.send_audio(to_phone, media_id, is_voice=(ext == ".ogg"))
    except Exception as exc:
        # Text reply has already been sent; degrade gracefully without leaking text or phone.
        logger.warning("Failed to send optional voice reply (%s).", type(exc).__name__)


def _process_single_message(
    msg: IncomingWhatsAppMessage,
    *,
    db_path: Path,
    hmac_secret: str,
    wa_client: WhatsAppClient,
    stt_provider: SpeechToTextProvider,
    llm_client: LLMClient,
    tts_provider: TextToSpeechProvider | None = None,
    reference_date: date | None = None,
    output_dir: str | Path | None = None,
) -> None:
    try:
        user_id = hash_sender_id(msg.sender_phone, hmac_secret)
    except ValueError:
        logger.warning("Skipping WhatsApp message with invalid sender or HMAC config.")
        return

    with get_user_lock(user_id):
        if not mark_message_if_new(db_path, msg.message_id):
            logger.info("Ignoring duplicate WhatsApp webhook message.")
            return

        try:
            heard_transcript: str | None = None
            text_to_process: str

            if msg.msg_type == "text":
                text_to_process = (msg.text_body or "").strip()
                if not text_to_process:
                    _safe_send(wa_client, msg.sender_phone, UNSUPPORTED_MESSAGE_HI)
                    return
            elif msg.msg_type == "audio":
                # Do NOT download or send voice audio to Sarvam STT before consent is granted.
                if not has_consent(db_path, user_id):
                    mark_consent_prompted(db_path, user_id)
                    _safe_send(wa_client, msg.sender_phone, CONSENT_PROMPT_HI)
                    return
                if not msg.media_id:
                    _safe_send(wa_client, msg.sender_phone, REPEAT_AUDIO_MESSAGE_HI)
                    return
                media = wa_client.download_media(msg.media_id)
                mime_base = normalize_mime_type(media.mime_type or msg.media_mime_type) or "audio/ogg"
                suffix = _MIME_TO_SUFFIX.get(mime_base, ".ogg")
                stt_result = transcribe_and_delete_bytes(
                    media.data,
                    stt_provider,
                    suffix=suffix,
                    mime_type=media.mime_type or msg.media_mime_type or "audio/ogg",
                )
                if not stt_result.ok or not stt_result.transcript:
                    _safe_send(
                        wa_client,
                        msg.sender_phone,
                        stt_result.user_message or REPEAT_AUDIO_MESSAGE_HI,
                    )
                    return
                heard_transcript = stt_result.transcript
                text_to_process = stt_result.transcript
            else:
                _safe_send(wa_client, msg.sender_phone, UNSUPPORTED_MESSAGE_HI)
                return

            response = handle_message(
                db_path=db_path,
                llm_client=llm_client,
                user_id=user_id,
                message=text_to_process,
                reference_date=reference_date if reference_date is not None else today_ist(),
                output_dir=output_dir,
            )
            reply = format_whatsapp_reply(response, heard_transcript=heard_transcript)
            # Always send text reply first so amounts and confirmation cues stay readable.
            _safe_send(wa_client, msg.sender_phone, reply)
            if response.document_path:
                _safe_send_document(
                    wa_client,
                    msg.sender_phone,
                    response.document_path,
                    caption="Business Passport (self-reported)",
                )
            if tts_provider is not None and msg.msg_type == "audio":
                _safe_send_voice_reply(wa_client, tts_provider, msg.sender_phone, reply)
        except Exception as exc:
            # Never log message text, phone numbers, transcripts, or audio bytes.
            logger.warning("Background WhatsApp processing failed (%s).", type(exc).__name__)
            _safe_send(wa_client, msg.sender_phone, PROCESSING_ERROR_MESSAGE_HI)


def process_webhook_payload(
    payload: dict[str, Any],
    *,
    db_path: Path,
    hmac_secret: str,
    wa_client: WhatsAppClient,
    stt_provider: SpeechToTextProvider,
    llm_client: LLMClient,
    tts_provider: TextToSpeechProvider | None = None,
    reference_date: date | None = None,
    output_dir: str | Path | None = None,
) -> int:
    """Process all inbound messages inside a verified webhook payload. Returns count handled."""
    messages = parse_webhook_messages(payload)
    for msg in messages:
        _process_single_message(
            msg,
            db_path=db_path,
            hmac_secret=hmac_secret,
            wa_client=wa_client,
            stt_provider=stt_provider,
            llm_client=llm_client,
            tts_provider=tts_provider,
            reference_date=reference_date,
            output_dir=output_dir,
        )
    return len(messages)

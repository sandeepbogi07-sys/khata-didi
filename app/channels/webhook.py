"""FastAPI router for Meta WhatsApp Cloud API webhooks."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.channels.processor import process_webhook_payload
from app.channels.security import (
    is_webhook_configured,
    verify_verify_token,
    verify_webhook_signature,
)
from app.channels.whatsapp_client import WhatsAppClient, create_whatsapp_client_from_env
from app.config import load_settings, resolve_sqlite_path
from app.extraction.llm_client import LLMClient, create_llm_client_from_settings
from app.ledger.db import init_db
from app.speech.synthesizer import (
    TTSConfigurationError,
    TextToSpeechProvider,
    create_sarvam_tts_from_env,
    is_voice_replies_enabled,
)
from app.speech.transcriber import SpeechToTextProvider, create_sarvam_stt_from_env

router = APIRouter(prefix="/webhook", tags=["whatsapp"])


@dataclass(frozen=True)
class WebhookSecurityConfig:
    app_secret: str | None
    verify_token: str | None
    hmac_secret: str | None


def get_webhook_security_config() -> WebhookSecurityConfig:
    load_settings()
    return WebhookSecurityConfig(
        app_secret=os.environ.get("WHATSAPP_APP_SECRET"),
        verify_token=os.environ.get("WHATSAPP_VERIFY_TOKEN"),
        hmac_secret=os.environ.get("USER_ID_HMAC_SECRET"),
    )


def get_webhook_db_path() -> Path:
    settings = load_settings()
    db_path = Path(resolve_sqlite_path(settings.database_url))
    init_db(db_path)
    return db_path


def get_whatsapp_client() -> WhatsAppClient:
    return create_whatsapp_client_from_env()


def get_stt_provider() -> SpeechToTextProvider:
    return create_sarvam_stt_from_env()


def get_webhook_llm_client() -> LLMClient:
    return create_llm_client_from_settings(load_settings())


def get_optional_tts_provider() -> TextToSpeechProvider | None:
    if not is_voice_replies_enabled():
        return None
    try:
        return create_sarvam_tts_from_env()
    except TTSConfigurationError:
        return None


def _require_configured_security(sec: WebhookSecurityConfig) -> None:
    if not is_webhook_configured(
        app_secret=sec.app_secret,
        verify_token=sec.verify_token,
        hmac_secret=sec.hmac_secret,
    ):
        raise HTTPException(
            status_code=503,
            detail="Webhook security secrets are missing or still placeholders.",
        )


@router.get("/whatsapp", response_class=PlainTextResponse)
def verify_whatsapp_webhook(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    sec: WebhookSecurityConfig = Depends(get_webhook_security_config),
) -> PlainTextResponse:
    """Meta webhook verification handshake (GET /webhook/whatsapp)."""
    _require_configured_security(sec)

    if not hub_mode or not hub_verify_token or hub_challenge is None:
        raise HTTPException(status_code=400, detail="Missing webhook verification parameters.")

    if hub_mode == "subscribe" and verify_verify_token(hub_verify_token, sec.verify_token):
        return PlainTextResponse(content=hub_challenge, status_code=200)

    raise HTTPException(status_code=403, detail="Invalid webhook verify token.")


@router.post("/whatsapp")
async def receive_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    sec: WebhookSecurityConfig = Depends(get_webhook_security_config),
    db_path: Path = Depends(get_webhook_db_path),
    wa_client: WhatsAppClient = Depends(get_whatsapp_client),
    stt_provider: SpeechToTextProvider = Depends(get_stt_provider),
    llm_client: LLMClient = Depends(get_webhook_llm_client),
    tts_provider: TextToSpeechProvider | None = Depends(get_optional_tts_provider),
) -> dict[str, str]:
    """Verify Meta signature, acknowledge quickly with 200, and process in background."""
    _require_configured_security(sec)

    raw_body = await request.body()
    signature_header = request.headers.get("X-Hub-Signature-256")
    if not signature_header:
        raise HTTPException(status_code=401, detail="Missing X-Hub-Signature-256 header.")
    if not verify_webhook_signature(raw_body, signature_header, sec.app_secret):
        raise HTTPException(status_code=403, detail="Invalid webhook signature.")

    try:
        payload: Any = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook payload must be a JSON object.")

    assert sec.hmac_secret is not None
    background_tasks.add_task(
        process_webhook_payload,
        payload,
        db_path=db_path,
        hmac_secret=sec.hmac_secret,
        wa_client=wa_client,
        stt_provider=stt_provider,
        llm_client=llm_client,
        tts_provider=tts_provider,
    )
    return {"status": "received"}

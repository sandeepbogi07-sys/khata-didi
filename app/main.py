from __future__ import annotations

import hmac
import os
from datetime import date as dt_date
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, field_validator

from app.channels.webhook import router as whatsapp_router
from app.config import (
    is_missing_or_placeholder,
    load_settings,
    resolve_sqlite_path,
    today_ist,
)
from app.extraction.conversation import MessageResponse, handle_message
from app.extraction.llm_client import (
    LLMClient,
    LLMConfigurationError,
    LLMRequestError,
    create_llm_client_from_settings,
)
from app.ledger.calculations import calculate_daily_totals
from app.ledger.db import init_db, list_entries_for_date
from app.ledger.models import DailyTotals

app = FastAPI(
    title="Khata Didi",
    description=(
        "Turns Hindi/Hinglish messages into confirmed ledger entries, "
        "a Business Passport PDF, scheme matches with sources, and a draft Mudra loan application."
    ),
    version="0.1.0",
)

app.include_router(whatsapp_router)


class MessageRequest(BaseModel):
    """Inbound text message payload for testing the ledger conversation."""

    user_id: str
    message: str
    date: dt_date | None = None

    @field_validator("user_id", "message", mode="before")
    @classmethod
    def _strip_non_empty(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()


def get_db_path() -> Path:
    """Resolve the configured SQLite database path and ensure schema exists."""
    settings = load_settings()
    db_path = Path(resolve_sqlite_path(settings.database_url))
    init_db(db_path)
    return db_path


def get_llm_client() -> LLMClient:
    """Create the OpenAI-compatible LLM client from environment/.env settings."""
    settings = load_settings()
    return create_llm_client_from_settings(settings)


def require_dev_endpoints_enabled(
    x_dev_api_key: str | None = Header(default=None, alias="X-Dev-API-Key"),
) -> None:
    """Keep POST /message and GET /totals disabled unless explicitly enabled with a dev API key."""
    load_settings()
    enabled = os.environ.get("ENABLE_DEV_ENDPOINTS", "").strip().lower() in ("true", "1", "yes")
    if not enabled:
        raise HTTPException(status_code=404, detail="Not found")

    expected_key = os.environ.get("DEV_API_KEY")
    if is_missing_or_placeholder(expected_key):
        raise HTTPException(
            status_code=503,
            detail="DEV_API_KEY is missing or still a placeholder.",
        )
    assert expected_key is not None
    if not x_dev_api_key or not hmac.compare_digest(x_dev_api_key.strip(), expected_key.strip()):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Dev-API-Key header.")


@app.get("/health")
def health_check() -> dict[str, str]:
    """Basic service health check."""
    return {"status": "ok", "service": "khata-didi"}


@app.post("/message", response_model=MessageResponse)
def post_message(
    payload: MessageRequest,
    _dev: None = Depends(require_dev_endpoints_enabled),
    db_path: Path = Depends(get_db_path),
    llm_client: LLMClient = Depends(get_llm_client),
) -> MessageResponse:
    """Handle one conversational text message for a user_id."""
    try:
        return handle_message(
            db_path=db_path,
            llm_client=llm_client,
            user_id=payload.user_id,
            message=payload.message,
            reference_date=payload.date if payload.date is not None else today_ist(),
        )
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except LLMRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/totals", response_model=DailyTotals)
def get_daily_totals(
    user_id: str = Query(..., min_length=1),
    target_date: dt_date | None = Query(default=None, alias="date"),
    _dev: None = Depends(require_dev_endpoints_enabled),
    db_path: Path = Depends(get_db_path),
) -> DailyTotals:
    """Return Python-calculated daily totals for one user_id and date (defaults to today IST)."""
    cleaned_user_id = user_id.strip()
    if not cleaned_user_id:
        raise HTTPException(status_code=422, detail="user_id must be a non-empty string")
    effective_date = target_date if target_date is not None else today_ist()
    entries = list_entries_for_date(db_path, cleaned_user_id, effective_date)
    return calculate_daily_totals(entries, user_id=cleaned_user_id, target_date=effective_date)

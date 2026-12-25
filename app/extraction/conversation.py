"""Per-user confirmation and correction conversation flow backed by SQLite drafts."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.config import today_ist
from app.extraction.commands import (
    clear_pending_delete,
    handle_pending_delete_step,
    handle_post_consent_command,
)
from app.extraction.consent import (
    CONSENT_DECLINED_HI,
    CONSENT_GRANTED_HI,
    CONSENT_PROMPT_HI,
    CONSENT_WITHDRAWN_HI,
    decline_consent,
    get_consent,
    grant_consent,
    mark_consent_prompted,
    withdraw_consent,
)
from app.extraction.extractor import extract_entries
from app.extraction.llm_client import LLMClient
from app.ledger.calculations import calculate_daily_totals
from app.ledger.db import (
    commit_draft,
    delete_draft,
    get_draft,
    list_entries_for_date,
    upsert_draft,
)
from app.ledger.models import DailyTotals, LedgerEntry, decimal_to_json_number

ConversationStatus = Literal[
    "consent_required",
    "consent_granted",
    "consent_withdrawn",
    "delete_confirmation_required",
    "data_deleted",
    "command_result",
    "awaiting_confirmation",
    "needs_clarification",
    "saved",
    "cancelled",
]

_CONFIRM_WORDS = {
    "haan",
    "haa",
    "ha",
    "han",
    "haanji",
    "haaji",
    "hanji",
    "haji",
    "jihaan",
    "jiha",
    "yes",
    "हाँ",
    "हां",
    "हाँजी",
    "हांजी",
    "जीहाँ",
    "जीहां",
}
_CONSENT_AGREE_WORDS = _CONFIRM_WORDS | {"sehmat", "सहमत", "agree", "iagree"}
_CANCEL_WORDS = {"nahi", "nahin", "cancel", "no", "नहीं", "नही"}
_WITHDRAW_WORDS = {"bandkaro", "बंदकरो"}
_NORMALIZE_RE = re.compile(r"[\s.!?,।॥…\"'“”‘’\u200b\u200c\u200d\ufeff]+")


class MessageResponse(BaseModel):
    """Response returned by POST /message."""

    user_id: str
    status: ConversationStatus
    reply: str
    saved: bool
    pending_entries: list[LedgerEntry] = []
    saved_entries: list[LedgerEntry] = []
    daily_totals: DailyTotals | None = None
    document_path: str | None = None


def _normalize_command(text: str) -> str:
    return _NORMALIZE_RE.sub("", text.strip().lower())


def _format_entry_line(entry: LedgerEntry) -> str:
    label = "Sale" if entry.type == "sale" else "Expense"
    qty_part = f" x{entry.quantity}" if entry.quantity is not None else ""
    amt = decimal_to_json_number(entry.amount_inr)
    return f"- {entry.date.isoformat()} | {label} | {entry.item}{qty_part} | ₹{amt}"


def _format_confirmation_reply(
    entries: Sequence[LedgerEntry],
    *,
    prefix: str = "",
    notices: Sequence[str] = (),
) -> str:
    notice_block = "\n".join(notices) + "\n" if notices else ""
    lines = [_format_entry_line(entry) for entry in entries]
    header = prefix or "Please check these entries:"
    return (
        f"{notice_block}{header}\n"
        + "\n".join(lines)
        + '\nReply "haan" to save, send a correction or new entry, or reply "nahi" to cancel.'
    )


def _format_saved_reply(entries: Sequence[LedgerEntry], totals: DailyTotals) -> str:
    sales = decimal_to_json_number(totals.total_sales_inr)
    expenses = decimal_to_json_number(totals.total_expenses_inr)
    net = decimal_to_json_number(totals.net_inr)
    return (
        f"Saved {len(entries)} entry/entries.\n"
        f"Totals for {totals.date.isoformat()}: Sales ₹{sales}, Expenses ₹{expenses}, Net ₹{net}."
    )


def _with_notices(notices: Sequence[str], body: str) -> str:
    if not notices:
        return body
    return "\n".join(notices) + "\n" + body


def handle_message(
    *,
    db_path: str | Path,
    llm_client: LLMClient,
    user_id: str,
    message: str,
    reference_date: date | None = None,
    output_dir: str | Path | None = None,
) -> MessageResponse:
    """Process one user message through consent, commands, extraction, confirmation, and SQLite."""
    cleaned_user_id = user_id.strip()
    if not cleaned_user_id:
        raise ValueError("user_id must be a non-empty string")
    ref_date = reference_date if reference_date is not None else today_ist()
    command = _normalize_command(message)

    # "band karo" always withdraws consent, discards pending draft, and stops processing.
    if command in _WITHDRAW_WORDS:
        clear_pending_delete(db_path, cleaned_user_id)
        withdraw_consent(db_path, cleaned_user_id)
        delete_draft(db_path, cleaned_user_id)
        return MessageResponse(
            user_id=cleaned_user_id,
            status="consent_withdrawn",
            reply=CONSENT_WITHDRAWN_HI,
            saved=False,
            pending_entries=[],
        )

    # "delete my data" works even without consent or after "band karo", with separate confirmation.
    delete_outcome = handle_pending_delete_step(
        db_path, cleaned_user_id, message, output_dir=output_dir
    )
    if delete_outcome is not None:
        return MessageResponse(
            user_id=cleaned_user_id,
            status=delete_outcome.status,  # type: ignore[arg-type]
            reply=delete_outcome.reply,
            saved=False,
            pending_entries=[],
        )

    # Enforce explicit consent before any LLM call, draft creation, or ledger action.
    # A consent "haan" returns immediately and never confirms a pending draft.
    consent = get_consent(db_path, cleaned_user_id)
    if consent is None or consent.status != "granted":
        if consent is not None and consent.status == "prompted":
            if command in _CONSENT_AGREE_WORDS:
                grant_consent(db_path, cleaned_user_id)
                return MessageResponse(
                    user_id=cleaned_user_id,
                    status="consent_granted",
                    reply=CONSENT_GRANTED_HI,
                    saved=False,
                    pending_entries=[],
                )
            if command in _CANCEL_WORDS:
                decline_consent(db_path, cleaned_user_id)
                delete_draft(db_path, cleaned_user_id)
                return MessageResponse(
                    user_id=cleaned_user_id,
                    status="consent_withdrawn",
                    reply=CONSENT_DECLINED_HI,
                    saved=False,
                    pending_entries=[],
                )

        mark_consent_prompted(db_path, cleaned_user_id)
        return MessageResponse(
            user_id=cleaned_user_id,
            status="consent_required",
            reply=CONSENT_PROMPT_HI,
            saved=False,
            pending_entries=[],
        )

    # Deterministic Member B integration commands (zero LLM calls).
    cmd_outcome = handle_post_consent_command(
        db_path,
        cleaned_user_id,
        message,
        reference_date=ref_date,
        output_dir=output_dir,
    )
    if cmd_outcome is not None:
        return MessageResponse(
            user_id=cleaned_user_id,
            status=cmd_outcome.status,  # type: ignore[arg-type]
            reply=cmd_outcome.reply,
            saved=False,
            pending_entries=[],
            document_path=cmd_outcome.document_path,
        )

    draft = get_draft(db_path, cleaned_user_id)

    if command in _CONFIRM_WORDS:
        if draft is None:
            return MessageResponse(
                user_id=cleaned_user_id,
                status="needs_clarification",
                reply="Abhi koi draft pending nahi hai. Please send a sale or expense first.",
                saved=False,
            )
        if draft.status != "awaiting_confirmation" or not draft.entries:
            question = draft.clarification_question or "Please clarify the missing details first."
            return MessageResponse(
                user_id=cleaned_user_id,
                status="needs_clarification",
                reply=f"Save karne se pehle ek sawal: {question}",
                saved=False,
                pending_entries=draft.entries,
            )

        saved_entries = commit_draft(db_path, cleaned_user_id, draft.entries)
        totals_date = (
            ref_date
            if any(entry.date == ref_date for entry in saved_entries)
            else max(entry.date for entry in saved_entries)
        )
        day_entries = list_entries_for_date(db_path, cleaned_user_id, totals_date)
        totals = calculate_daily_totals(day_entries, user_id=cleaned_user_id, target_date=totals_date)
        return MessageResponse(
            user_id=cleaned_user_id,
            status="saved",
            reply=_format_saved_reply(saved_entries, totals),
            saved=True,
            saved_entries=saved_entries,
            daily_totals=totals,
        )

    if command in _CANCEL_WORDS:
        delete_draft(db_path, cleaned_user_id)
        return MessageResponse(
            user_id=cleaned_user_id,
            status="cancelled",
            reply="Okay, pending entries discard kar di hain. Kuch save nahi hua.",
            saved=False,
        )

    if draft is not None:
        result = extract_entries(
            message,
            user_id=cleaned_user_id,
            llm_client=llm_client,
            reference_date=ref_date,
            existing_entries=draft.entries,
            prior_pending_message=draft.pending_message,
            prior_question=draft.clarification_question,
        )
        if result.status == "needs_clarification":
            preserved = result.entries
            question = result.question or "Please clarify the missing details."
            combined_pending = (
                f"{draft.pending_message}\n{message}" if draft.pending_message else message
            )
            upsert_draft(
                db_path,
                user_id=cleaned_user_id,
                status="needs_clarification",
                entries=preserved,
                pending_message=combined_pending,
                clarification_question=question,
            )
            return MessageResponse(
                user_id=cleaned_user_id,
                status="needs_clarification",
                reply=_with_notices(result.notices, question),
                saved=False,
                pending_entries=preserved,
            )

        if result.action == "remove" and not result.entries:
            delete_draft(db_path, cleaned_user_id)
            return MessageResponse(
                user_id=cleaned_user_id,
                status="cancelled",
                reply=_with_notices(
                    result.notices, "All pending entries were removed. Kuch save nahi hua."
                ),
                saved=False,
            )

        if result.dropped_unpaid and not result.entries:
            delete_draft(db_path, cleaned_user_id)
            return MessageResponse(
                user_id=cleaned_user_id,
                status="cancelled",
                reply=_with_notices(result.notices, "Koi entry save nahi ki gayi."),
                saved=False,
                pending_entries=[],
            )

        upsert_draft(
            db_path,
            user_id=cleaned_user_id,
            status="awaiting_confirmation",
            entries=result.entries,
            pending_message=None,
            clarification_question=None,
        )
        prefix = (
            "Draft updated with your new entry:"
            if result.action == "add"
            else "Draft updated:"
        )
        return MessageResponse(
            user_id=cleaned_user_id,
            status="awaiting_confirmation",
            reply=_format_confirmation_reply(result.entries, prefix=prefix, notices=result.notices),
            saved=False,
            pending_entries=result.entries,
        )

    result = extract_entries(
        message,
        user_id=cleaned_user_id,
        llm_client=llm_client,
        reference_date=ref_date,
    )
    if result.status == "needs_clarification":
        question = result.question or "Please clarify the item, sale/expense, and amount in INR."
        upsert_draft(
            db_path,
            user_id=cleaned_user_id,
            status="needs_clarification",
            entries=result.entries,
            pending_message=message,
            clarification_question=question,
        )
        return MessageResponse(
            user_id=cleaned_user_id,
            status="needs_clarification",
            reply=_with_notices(result.notices, question),
            saved=False,
            pending_entries=result.entries,
        )

    if result.dropped_unpaid and not result.entries:
        delete_draft(db_path, cleaned_user_id)
        return MessageResponse(
            user_id=cleaned_user_id,
            status="cancelled",
            reply=_with_notices(result.notices, "Koi entry save nahi ki gayi."),
            saved=False,
            pending_entries=[],
        )

    upsert_draft(
        db_path,
        user_id=cleaned_user_id,
        status="awaiting_confirmation",
        entries=result.entries,
        pending_message=None,
        clarification_question=None,
    )
    return MessageResponse(
        user_id=cleaned_user_id,
        status="awaiting_confirmation",
        reply=_format_confirmation_reply(result.entries, notices=result.notices),
        saved=False,
        pending_entries=result.entries,
    )

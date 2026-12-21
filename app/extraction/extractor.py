"""LLM-assisted extraction and strict Python validation of Hindi/Hinglish ledger entries."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from app.config import today_ist
from app.extraction.llm_client import LLMClient
from app.ledger.models import LedgerEntry, to_decimal_inr

ActionType = Literal["add", "update", "remove", "clarify"]

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)

_EXTRACT_SYSTEM_PROMPT = """You extract structured small-business ledger entries from Hindi or Hinglish messages.

Return ONLY a valid JSON object matching this exact structure:
{
  "action": "add",
  "entries": [
    {
      "date": "YYYY-MM-DD",
      "type": "sale" or "expense" or null,
      "item": "short item description or null",
      "quantity": number or null,
      "amount_inr": number or null
    }
  ],
  "clarification_question": "short question in simple Hinglish/English or null"
}

Rules:
- NEVER calculate totals, profits, sums, or arithmetic.
- NEVER guess amount_inr or type (sale vs expense). If unclear or missing, set that field to null and ask a short question in clarification_question.
- "aaj" or omitted date means the provided reference_date (IST). "kal" for a completed sale/expense means the day before reference_date.
- Return amount_inr as a JSON number, never as a string.
- quantity is optional (null if not mentioned).
- Split multiple transactions in one sentence into separate items in entries.
"""

_UPDATE_SYSTEM_PROMPT = """You update a pending list of small-business ledger entries based on the user's latest Hindi or Hinglish message.

Return ONLY a valid JSON object matching this exact structure:
{
  "action": "add" | "update" | "remove" | "clarify",
  "entries": [
    {
      "date": "YYYY-MM-DD",
      "type": "sale" or "expense" or null,
      "item": "short item description or null",
      "quantity": number or null,
      "amount_inr": number or null
    }
  ],
  "clarification_question": "short question in simple Hinglish/English or null"
}

Rules:
- If the user mentions a NEW sale or expense (instead of correcting an existing entry), set action to "add" and KEEP every existing entry alongside the new entry/entries. Never drop existing entries.
- If the user is correcting an existing entry or answering a clarification question, set action to "update", change ONLY the affected field(s), and KEEP all other existing entries unchanged.
- Set action to "remove" ONLY if the user explicitly asks to remove/delete an entry.
- NEVER calculate totals, profits, sums, or arithmetic.
- NEVER guess amount_inr or type (sale vs expense). If unclear or missing, set it to null, set action to "clarify", and ask a short question in clarification_question.
- Return amount_inr as a JSON number, never as a string.
"""


class _CandidateEntry(BaseModel):
    date: Any = None
    type: Any = None
    item: Any = None
    quantity: Any = None
    amount_inr: Any = None


class _ExtractionPayload(BaseModel):
    action: ActionType = "add"
    entries: list[_CandidateEntry] = []
    clarification_question: str | None = None


@dataclass(frozen=True)
class ExtractionResult:
    """Validated result from extracting or updating ledger entries."""

    status: Literal["ready", "needs_clarification"]
    action: ActionType
    entries: list[LedgerEntry] = field(default_factory=list)
    question: str | None = None
    issues: list[str] = field(default_factory=list)


def _strip_code_fences(raw_text: str) -> str:
    text = raw_text.strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _entry_key(entry: LedgerEntry) -> tuple[date, str, str, float | None, Decimal]:
    qty = None if entry.quantity is None else float(entry.quantity)
    return (entry.date, entry.type, entry.item.strip().lower(), qty, entry.amount_inr)


def _contains_all_existing(
    existing: Sequence[LedgerEntry], returned: Sequence[LedgerEntry]
) -> bool:
    existing_counts = Counter(_entry_key(e) for e in existing)
    returned_counts = Counter(_entry_key(e) for e in returned)
    return all(returned_counts[k] >= count for k, count in existing_counts.items())


def _parse_candidate_date(raw_date: Any, reference_date: date) -> tuple[date | None, str | None]:
    if raw_date is None or (isinstance(raw_date, str) and not raw_date.strip()):
        return reference_date, None
    if isinstance(raw_date, date):
        return raw_date, None
    if isinstance(raw_date, str):
        try:
            return date.fromisoformat(raw_date.strip()), None
        except ValueError:
            return None, f"Invalid date '{raw_date}'. Please use YYYY-MM-DD."
    return None, f"Invalid date '{raw_date}'. Please confirm the date."


def _validate_candidates(
    candidates: Sequence[_CandidateEntry],
    user_id: str,
    reference_date: date,
) -> tuple[list[LedgerEntry], list[str], list[str]]:
    """Validate raw candidate dicts, collecting human-readable issues and questions."""
    validated: list[LedgerEntry] = []
    issues: list[str] = []
    questions: list[str] = []

    for idx, candidate in enumerate(candidates, start=1):
        item_label = (
            candidate.item.strip()
            if isinstance(candidate.item, str) and candidate.item.strip()
            else f"entry #{idx}"
        )

        parsed_date, date_issue = _parse_candidate_date(candidate.date, reference_date)
        entry_ok = True
        if date_issue is not None:
            issues.append(date_issue)
            questions.append(f"Please clarify the date for {item_label} (YYYY-MM-DD).")
            entry_ok = False

        entry_type = candidate.type
        if isinstance(entry_type, str):
            entry_type = entry_type.strip().lower()
        if entry_type not in ("sale", "expense"):
            issues.append(f"Missing or unclear type for {item_label}.")
            questions.append(f"Is {item_label} a sale (bikri) or an expense (kharcha)?")
            entry_ok = False

        item_name = candidate.item.strip() if isinstance(candidate.item, str) else ""
        if not item_name:
            issues.append(f"Missing item name for entry #{idx}.")
            questions.append(f"Which item is entry #{idx} for?")
            entry_ok = False

        amount_value: Decimal | None = None
        if candidate.amount_inr is None:
            issues.append(f"Missing amount_inr for {item_label}.")
            questions.append(f"How much INR was {item_label}?")
            entry_ok = False
        else:
            try:
                amount_value = to_decimal_inr(candidate.amount_inr)
                if amount_value <= 0:
                    raise ValueError("amount_inr must be greater than 0")
            except ValueError:
                issues.append(f"Invalid amount_inr ({candidate.amount_inr!r}) for {item_label}.")
                questions.append(f"Please confirm the amount in INR for {item_label}.")
                entry_ok = False

        qty_value: int | float | None = None
        if candidate.quantity is not None:
            if isinstance(candidate.quantity, bool):
                issues.append(f"Invalid quantity for {item_label}.")
                questions.append(f"Please confirm the quantity for {item_label}.")
                entry_ok = False
            else:
                try:
                    num = float(candidate.quantity)
                    if num <= 0:
                        raise ValueError("quantity must be positive")
                    qty_value = int(num) if num.is_integer() else num
                except (TypeError, ValueError):
                    issues.append(f"Invalid quantity ({candidate.quantity!r}) for {item_label}.")
                    questions.append(f"Please confirm the quantity for {item_label}.")
                    entry_ok = False

        if entry_ok and parsed_date is not None and amount_value is not None:
            try:
                validated.append(
                    LedgerEntry(
                        user_id=user_id,
                        date=parsed_date,
                        type=entry_type,
                        item=item_name,
                        quantity=qty_value,
                        amount_inr=amount_value,
                    )
                )
            except ValidationError as exc:
                issues.append(str(exc))
                questions.append(f"Please clarify the details for {item_label}.")

    return validated, issues, questions


def _build_question(llm_question: str | None, derived_questions: Sequence[str]) -> str:
    if llm_question and llm_question.strip():
        return llm_question.strip()
    if derived_questions:
        return " ".join(dict.fromkeys(derived_questions))
    return "Could you please share the item, whether it is a sale or expense, and the amount in INR?"


def extract_entries(
    message: str,
    user_id: str,
    llm_client: LLMClient,
    reference_date: date | None = None,
    *,
    existing_entries: Sequence[LedgerEntry] = (),
    prior_pending_message: str | None = None,
    prior_question: str | None = None,
) -> ExtractionResult:
    """Turn a Hindi/Hinglish message into validated LedgerEntry objects or a clarifying question."""
    ref_date = reference_date if reference_date is not None else today_ist()
    has_draft_context = bool(existing_entries) or bool(prior_pending_message)

    if has_draft_context:
        system_prompt = _UPDATE_SYSTEM_PROMPT
        existing_payload = [
            {
                "date": entry.date.isoformat(),
                "type": entry.type,
                "item": entry.item,
                "quantity": entry.quantity,
                "amount_inr": entry.model_dump(mode="json")["amount_inr"],
            }
            for entry in existing_entries
        ]
        user_prompt = json.dumps(
            {
                "reference_date": ref_date.isoformat(),
                "existing_draft_entries": existing_payload,
                "previous_unresolved_message": prior_pending_message,
                "previous_question": prior_question,
                "user_message": message,
            },
            ensure_ascii=False,
        )
    else:
        system_prompt = _EXTRACT_SYSTEM_PROMPT
        user_prompt = json.dumps(
            {
                "reference_date": ref_date.isoformat(),
                "user_message": message,
            },
            ensure_ascii=False,
        )

    raw_response = llm_client.complete_json(system_prompt, user_prompt)
    cleaned = _strip_code_fences(raw_response)

    try:
        decoded = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        return ExtractionResult(
            status="needs_clarification",
            action="clarify",
            entries=list(existing_entries),
            question="Samajh nahi aaya. Please repeat the item, sale/expense, and amount in INR.",
            issues=[f"Invalid JSON from LLM: {exc.msg}"],
        )

    try:
        payload = _ExtractionPayload.model_validate(decoded)
    except ValidationError as exc:
        return ExtractionResult(
            status="needs_clarification",
            action="clarify",
            entries=list(existing_entries),
            question="Details clear nahi hui. Please tell me the item, sale/expense, and amount in INR.",
            issues=[f"Schema validation error: {exc}"],
        )

    if not payload.entries and payload.action != "remove":
        return ExtractionResult(
            status="needs_clarification",
            action="clarify",
            entries=list(existing_entries),
            question=_build_question(payload.clarification_question, ()),
            issues=["No ledger entries found in LLM response."],
        )

    validated, issues, derived_questions = _validate_candidates(
        payload.entries, user_id=user_id, reference_date=ref_date
    )

    if issues or (payload.clarification_question and payload.clarification_question.strip()):
        return ExtractionResult(
            status="needs_clarification",
            action="clarify",
            entries=list(existing_entries),
            question=_build_question(payload.clarification_question, derived_questions),
            issues=issues or ["LLM requested clarification."],
        )

    if existing_entries:
        if payload.action == "add":
            if _contains_all_existing(existing_entries, validated) and len(validated) >= len(
                existing_entries
            ):
                merged = validated
            else:
                merged = [*existing_entries, *validated]
            return ExtractionResult(status="ready", action="add", entries=merged)

        if payload.action == "update" and len(validated) < len(existing_entries):
            return ExtractionResult(
                status="needs_clarification",
                action="clarify",
                entries=list(existing_entries),
                question=(
                    "Purani draft entries hataun ya rakhoon? "
                    "Please clarify so nothing is dropped by mistake."
                ),
                issues=[
                    "Refused to silently drop existing draft entries during update "
                    f"(had {len(existing_entries)}, received {len(validated)})."
                ],
            )

        if payload.action == "clarify":
            return ExtractionResult(
                status="needs_clarification",
                action="clarify",
                entries=list(existing_entries),
                question=_build_question(payload.clarification_question, ()),
                issues=["LLM requested clarification."],
            )

    return ExtractionResult(status="ready", action=payload.action, entries=validated)

"""LLM-assisted extraction and strict Python validation of Hindi/Hinglish ledger entries."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from app.config import today_ist
from app.extraction.llm_client import LLMClient
from app.ledger.models import LedgerEntry, to_decimal_inr

ActionType = Literal["add", "update", "remove", "clarify"]
PaymentStatus = Literal["settled", "unpaid", "partial", "unclear"]

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)

# Backup keyword check: strictly "udhaar"/"udhar"/"उधार" ONLY — never "baaki"/"baki"/"बाकी".
_UDHAAR_BACKUP_RE = re.compile(r"(?:\budhaar\b|\budhar\b|उधार)", re.IGNORECASE)
_EXPLICIT_UNPAID_RE = re.compile(
    r"(?:\bnahi\s+mil[ae]\b|\bnahin\s+mil[ae]\b|\bnahi\s+diy[ae]\b|\bnahin\s+diy[ae]\b|"
    r"\bnot\s+paid\b|\bnot\s+received\b|\bunpaid\b|नहीं\s+मिले|नहीं\s+मिला|नहीं\s+दिए|नहीं\s+दिया)",
    re.IGNORECASE,
)
_EXPLICIT_SETTLED_RE = re.compile(
    r"(?:\bmil\s+gay[ae]\b|\bmil\s+gaya\b|\bmila\b|\baa\s+gay[ae]\b|\bde\s+diy[ae]\b|"
    r"\bchukta\b|\bpaid\b|\breceived\b|\bclear(?:ed)?\b|"
    r"मिल\s+गए|मिल\s+गया|मिला|आ\s+गए|दे\s+दिए|दे\s+दिया|चुकता)",
    re.IGNORECASE,
)

_TODAY_TOKENS = {"aaj", "today", "आज"}
_YESTERDAY_TOKENS = {"kal", "yesterday", "कल"}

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
      "amount_inr": number or null,
      "payment_status": "settled" | "unpaid" | "partial" | "unclear",
      "received_or_paid_amount_inr": number or null
    }
  ],
  "clarification_question": "short question in simple Hinglish/Hindi or null"
}

Rules:
- Split multiple items or transactions in one message into separate entries.
- Convert Hindi number words in both Hinglish and Devanagari into JSON numbers (e.g. ek=1, do=2, paanch=5, das=10, baarah=12, bees=20, sau=100, dedh sau=150, dhai sau=250, paanch sau=500, aath sau=800, hazaar=1000, बारह=12, आठ सौ=800, डेढ़ सौ=150, ढाई सौ=250).
- NEVER calculate totals, differences, profits, sums, or arithmetic.
- NEVER guess amount_inr or type (sale vs expense). If unclear or missing, set that field to null and ask a short question in clarification_question.
- "aaj" or omitted date means the provided reference_date (IST). "kal" for a completed past sale/expense means reference_date minus 1 day (YYYY-MM-DD). If "kal" refers to a future promise, ask instead of guessing.
- Note that "baaki"/"baki"/"बाकी" often just means "remaining" (e.g. "baaki 2 tiffin bache") and is NOT udhaar unless context shows unpaid credit.
- Payment status (DEFAULT is "settled"):
  - Normal everyday Hindi/Hinglish phrases like "800 aaye", "aath sau ke bike", "sabzi li", "sabzi 300 ki", "bech diye" ALWAYS mean payment_status="settled" with received_or_paid_amount_inr=null. Do NOT ask whether money was received/paid unless credit/unpaid payment is mentioned!
  - Use "unpaid", "partial", or "unclear" ONLY when the message explicitly indicates credit, delayed payment, unpaid amount, or partial payment (e.g. "udhaar", "credit", "abhi paise nahi mile", "paise nahi diye", "baad mein dunga", "500 mein se 200 mil gaye").
  - Set payment_status="unpaid" when money was explicitly NOT received or NOT paid (e.g. full udhaar sale or unpaid purchase).
  - Set payment_status="partial" when only part of the amount was received or paid. Put ONLY the exact amount the user stated as actually received/paid into received_or_paid_amount_inr. NEVER subtract or calculate it (if not explicitly stated, set received_or_paid_amount_inr to null).
  - Set payment_status="unclear" ONLY when udhaar/credit is mentioned and it is unclear whether money was received/paid; ask in clarification_question.
- Return all monetary fields as JSON numbers, never as strings.
- quantity is optional (null if not mentioned).

Examples (assuming reference_date="2026-12-21"):
Input: "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki."
Output: {"action":"add","entries":[{"date":"2026-12-21","type":"sale","item":"tiffin","quantity":12,"amount_inr":800,"payment_status":"settled","received_or_paid_amount_inr":null},{"date":"2026-12-21","type":"expense","item":"sabzi","quantity":null,"amount_inr":300,"payment_status":"settled","received_or_paid_amount_inr":null}],"clarification_question":null}

Input: "Kal baarah tiffin aath sau ke bike, dedh sau ki sabzi li."
Output: {"action":"add","entries":[{"date":"2026-12-20","type":"sale","item":"tiffin","quantity":12,"amount_inr":800,"payment_status":"settled","received_or_paid_amount_inr":null},{"date":"2026-12-20","type":"expense","item":"sabzi","quantity":null,"amount_inr":150,"payment_status":"settled","received_or_paid_amount_inr":null}],"clarification_question":null}

Input: "Ramesh ko 500 ka tiffin diya, 200 mil gaye, baaki udhaar."
Output: {"action":"add","entries":[{"date":"2026-12-21","type":"sale","item":"tiffin","quantity":null,"amount_inr":500,"payment_status":"partial","received_or_paid_amount_inr":200}],"clarification_question":null}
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
      "amount_inr": number or null,
      "payment_status": "settled" | "unpaid" | "partial" | "unclear",
      "received_or_paid_amount_inr": number or null
    }
  ],
  "clarification_question": "short question in simple Hinglish/Hindi or null"
}

Rules:
- If the user mentions a NEW sale or expense (instead of correcting an existing entry), set action to "add" and KEEP every existing entry alongside the new entry/entries. Never drop existing entries.
- If the user is correcting an existing entry or answering a clarification question, set action to "update", change ONLY the affected field(s), and KEEP all other existing entries unchanged.
- Set action to "remove" ONLY if the user explicitly asks to remove/delete an entry.
- Convert Hindi number words in Hinglish and Devanagari into JSON numbers.
- "kal" for a completed past transaction means reference_date minus 1 day (YYYY-MM-DD).
- NEVER calculate totals, differences, profits, sums, or arithmetic.
- NEVER guess amount_inr or type (sale vs expense). If unclear or missing, set it to null and ask a short question in clarification_question.
- Note that "baaki"/"baki"/"बाकी" often just means "remaining" and is NOT udhaar unless context shows unpaid credit.
- Udhaar / pending payment: use payment_status="settled" | "unpaid" | "partial" | "unclear" accurately. For "partial", put ONLY the explicitly stated received/paid amount into received_or_paid_amount_inr (never calculate by subtraction; leave null if unstated).
- Return all monetary fields as JSON numbers, never as strings.
"""


class _CandidateEntry(BaseModel):
    date: Any = None
    type: Any = None
    item: Any = None
    quantity: Any = None
    amount_inr: Any = None
    payment_status: PaymentStatus = "settled"
    received_or_paid_amount_inr: Any = None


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
    notices: list[str] = field(default_factory=list)
    dropped_unpaid: bool = False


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


def _entries_equal(left: Sequence[LedgerEntry], right: Sequence[LedgerEntry]) -> bool:
    return Counter(_entry_key(e) for e in left) == Counter(_entry_key(e) for e in right)


def _merge_add_entries(
    existing: Sequence[LedgerEntry], incoming: Sequence[LedgerEntry]
) -> list[LedgerEntry]:
    if not existing:
        return list(incoming)
    if not incoming:
        return list(existing)
    if _entries_equal(existing, incoming):
        return list(existing)
    if len(incoming) > len(existing) and _contains_all_existing(existing, incoming):
        return list(incoming)
    return [*existing, *incoming]


def _merge_partial_entries(
    existing: Sequence[LedgerEntry], valid_incoming: Sequence[LedgerEntry]
) -> list[LedgerEntry]:
    """Keep all existing entries and add any valid entries from a partially clarified message."""
    if not existing:
        return list(valid_incoming)
    if not valid_incoming:
        return list(existing)
    if _contains_all_existing(existing, valid_incoming):
        return list(valid_incoming)

    existing_counts = Counter(_entry_key(e) for e in existing)
    merged = list(existing)
    for entry in valid_incoming:
        key = _entry_key(entry)
        if existing_counts[key] > 0:
            existing_counts[key] -= 1
        else:
            merged.append(entry)
    return merged


def _parse_candidate_date(raw_date: Any, reference_date: date) -> tuple[date | None, str | None]:
    if raw_date is None or (isinstance(raw_date, str) and not raw_date.strip()):
        return reference_date, None
    if isinstance(raw_date, date):
        return raw_date, None
    if isinstance(raw_date, str):
        cleaned = raw_date.strip()
        lowered = cleaned.lower()
        if lowered in _TODAY_TOKENS:
            return reference_date, None
        if lowered in _YESTERDAY_TOKENS:
            return reference_date - timedelta(days=1), None
        try:
            return date.fromisoformat(cleaned), None
        except ValueError:
            return None, f"Invalid date '{raw_date}'. Please use YYYY-MM-DD."
    return None, f"Invalid date '{raw_date}'. Please confirm the date."


def _apply_udhaar_backup(
    message: str, candidates: list[_CandidateEntry]
) -> list[_CandidateEntry]:
    """Backup guard strictly for 'udhaar'/'udhar'/'उधार' when LLM returned all 'settled'."""
    if not candidates or not _UDHAAR_BACKUP_RE.search(message):
        return candidates
    if any(candidate.payment_status != "settled" for candidate in candidates):
        return candidates

    if _EXPLICIT_UNPAID_RE.search(message):
        return [c.model_copy(update={"payment_status": "unpaid"}) for c in candidates]
    if _EXPLICIT_SETTLED_RE.search(message):
        return candidates
    return [c.model_copy(update={"payment_status": "unclear"}) for c in candidates]


def _unpaid_notice_hindi(item_label: str, entry_type: Any) -> str:
    if entry_type == "expense":
        return (
            f'"{item_label}" ki entry save nahi ki gayi kyunki abhi udhaar '
            "(bina payment ki kharid) ka hisaab is app mein supported nahi hai."
        )
    return (
        f'"{item_label}" ki entry save nahi ki gayi kyunki abhi udhaar '
        "ka hisaab is app mein supported nahi hai."
    )


def _partial_notice_hindi(item_label: str, received_amount: Decimal, entry_type: Any) -> str:
    verb = "diye" if entry_type == "expense" else "mile"
    amt_str = (
        str(int(received_amount))
        if received_amount == received_amount.to_integral_value()
        else str(received_amount.normalize())
    )
    return (
        f'"{item_label}" ke sirf ₹{amt_str} (jo {verb} gaye) rakhe gaye hain; '
        "baaki udhaar save nahi kiya gaya kyunki abhi udhaar ka hisaab supported nahi hai."
    )


def _udhaar_clarification_hindi(item_label: str, entry_type: Any) -> str:
    if entry_type == "expense":
        return (
            f'Kya "{item_label}" ke paise de diye gaye hain ya abhi nahi diye? '
            "Agar sirf kuch paise diye hain to kitne diye?"
        )
    return (
        f'Kya "{item_label}" ke paise mil gaye hain ya abhi nahi mile? '
        "Agar sirf kuch paise mile hain to kitne mile?"
    )


def _validate_candidates(
    candidates: Sequence[_CandidateEntry],
    user_id: str,
    reference_date: date,
) -> tuple[list[LedgerEntry], list[str], list[str], list[str], bool]:
    """Validate raw candidates, preserving valid entries and flagging unpaid udhaar entries."""
    validated: list[LedgerEntry] = []
    issues: list[str] = []
    questions: list[str] = []
    notices: list[str] = []
    dropped_unpaid = False

    for idx, candidate in enumerate(candidates, start=1):
        item_label = (
            candidate.item.strip()
            if isinstance(candidate.item, str) and candidate.item.strip()
            else f"entry #{idx}"
        )
        entry_type = candidate.type
        if isinstance(entry_type, str):
            entry_type = entry_type.strip().lower()

        if candidate.payment_status == "unpaid":
            dropped_unpaid = True
            notices.append(_unpaid_notice_hindi(item_label, entry_type))
            continue

        if candidate.payment_status == "unclear":
            issues.append(f"Unclear payment status for {item_label}.")
            questions.append(_udhaar_clarification_hindi(item_label, entry_type))
            continue

        parsed_date, date_issue = _parse_candidate_date(candidate.date, reference_date)
        entry_ok = True
        if date_issue is not None:
            issues.append(date_issue)
            questions.append(f"Please clarify the date for {item_label} (YYYY-MM-DD).")
            entry_ok = False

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
        if candidate.payment_status == "partial":
            # Never calculate received/paid amount from total; only accept explicit stated amount.
            raw_received = candidate.received_or_paid_amount_inr
            if raw_received is None:
                issues.append(f"Missing explicitly stated received/paid amount for {item_label}.")
                verb = "diye" if entry_type == "expense" else "mile"
                questions.append(
                    f'"{item_label}" ke kitne rupaye abhi {verb}? '
                    "Abhi udhaar ka hisaab supported nahi hai."
                )
                entry_ok = False
            else:
                try:
                    amount_value = to_decimal_inr(raw_received)
                    if amount_value <= 0:
                        raise ValueError("amount must be greater than 0")
                except ValueError:
                    issues.append(
                        f"Invalid received_or_paid_amount_inr ({raw_received!r}) for {item_label}."
                    )
                    verb = "diye" if entry_type == "expense" else "mile"
                    questions.append(
                        f'"{item_label}" ke kitne rupaye abhi {verb}? Please number mein batayein.'
                    )
                    entry_ok = False
        elif candidate.amount_inr is None:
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
                if candidate.payment_status == "partial":
                    dropped_unpaid = True
                    notices.append(_partial_notice_hindi(item_label, amount_value, entry_type))
            except ValidationError as exc:
                issues.append(str(exc))
                questions.append(f"Please clarify the details for {item_label}.")

    return validated, issues, questions, notices, dropped_unpaid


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

    candidates = _apply_udhaar_backup(message, payload.entries)
    validated, issues, derived_questions, notices, dropped_unpaid = _validate_candidates(
        candidates, user_id=user_id, reference_date=ref_date
    )

    if issues or (payload.clarification_question and payload.clarification_question.strip()):
        # Keep every valid item alongside existing draft entries so clarification never drops them.
        preserved = _merge_partial_entries(existing_entries, validated)
        # Prefer derived Hindi udhaar question when backup keyword check overrode LLM.
        llm_q = payload.clarification_question
        if derived_questions and not (llm_q and llm_q.strip()):
            question = _build_question(None, derived_questions)
        elif derived_questions and any("paise" in q or "kitne rupaye" in q for q in derived_questions):
            question = _build_question(None, derived_questions)
        else:
            question = _build_question(llm_q, derived_questions)
        return ExtractionResult(
            status="needs_clarification",
            action="clarify",
            entries=preserved,
            question=question,
            issues=issues or ["LLM requested clarification."],
            notices=notices,
            dropped_unpaid=dropped_unpaid,
        )

    if existing_entries:
        if payload.action == "add":
            merged = _merge_add_entries(existing_entries, validated)
            return ExtractionResult(
                status="ready",
                action="add",
                entries=merged,
                notices=notices,
                dropped_unpaid=dropped_unpaid,
            )

        if payload.action == "update" and len(validated) < len(existing_entries):
            if dropped_unpaid:
                # An unpaid udhaar entry was excluded; keep the rest of the draft intact.
                merged = _merge_partial_entries(existing_entries, validated)
                return ExtractionResult(
                    status="ready",
                    action="update",
                    entries=merged,
                    notices=notices,
                    dropped_unpaid=True,
                )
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
                notices=notices,
                dropped_unpaid=dropped_unpaid,
            )

        if payload.action == "clarify":
            return ExtractionResult(
                status="needs_clarification",
                action="clarify",
                entries=_merge_partial_entries(existing_entries, validated),
                question=_build_question(payload.clarification_question, ()),
                issues=["LLM requested clarification."],
                notices=notices,
                dropped_unpaid=dropped_unpaid,
            )

    return ExtractionResult(
        status="ready",
        action=payload.action,
        entries=validated,
        notices=notices,
        dropped_unpaid=dropped_unpaid,
    )

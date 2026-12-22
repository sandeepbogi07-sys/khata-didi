"""Chat command handlers integrating Member B's deterministic modules."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from app.applications import draft_loan
from app.config import now_ist
from app.passport import build_passport, delete_user_data, get_summary, weekly_insight
from app.schemes import match_schemes

_NORMALIZE_RE = re.compile(r"[\s.!?,।॥…\"'“”‘’\u200b\u200c\u200d\ufeff]+")

_SUMMARY_CMDS = {"summary", "hisaab", "hisab", "report", "हिसाब", "सारांश"}
_PASSPORT_CMDS = {"passport", "businesspassport", "pdf", "पासपोर्ट", "बिजनेसपासपोर्ट"}
_SCHEME_CMDS = {"scheme", "schemes", "yojana", "yojna", "योजना", "योजनाएं", "योजनाएँ"}
_LOAN_CMDS = {"loan", "mudra", "loandraft", "mudraloan", "लोन", "मुद्रा", "मुद्रालोन"}
_DELETE_CMDS = {
    "deletemydata",
    "datadelete",
    "deletedata",
    "meradatadeletekaro",
    "sabdeletekaro",
    "डेटाडिलीट",
    "मेराडेटाडिलीटकरो",
}
_DELETE_CONFIRM_CMDS = {
    "haandelete",
    "confirmdelete",
    "yesdelete",
    "haan",
    "haa",
    "ha",
    "han",
    "yes",
    "हाँ",
    "हां",
    "हाँडिलीट",
    "हांडिलीट",
}
_CANCEL_CMDS = {"nahi", "nahin", "cancel", "no", "नहीं", "नही"}

DELETE_CONFIRM_PROMPT_HI = (
    "Kya aap apna saara data (saved entries, pending drafts, consent aur generated files) "
    'hamesha ke liye delete karna chahte hain?\nPakka ho to "haan delete" likhein, warna "nahi" likhein.'
)
DELETE_CANCELLED_HI = "Theek hai, aapka koi data delete nahi kiya gaya. Sab safe hai."

_PENDING_DELETE_SCHEMA = """
CREATE TABLE IF NOT EXISTS pending_delete_confirmations (
    user_id TEXT PRIMARY KEY,
    requested_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class CommandOutput:
    """Result of executing an integrated chat command."""

    status: str  # command_result | delete_confirmation_required | data_deleted | cancelled
    reply: str
    document_path: str | None = None


def _norm(text: str) -> str:
    return _NORMALIZE_RE.sub("", text.strip().lower())


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path_text = str(db_path)
    if path_text != ":memory:":
        Path(path_text).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path_text)
    conn.executescript(_PENDING_DELETE_SCHEMA)
    return conn


def has_pending_delete(db_path: str | Path, user_id: str) -> bool:
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT 1 FROM pending_delete_confirmations WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def set_pending_delete(db_path: str | Path, user_id: str) -> None:
    conn = _connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO pending_delete_confirmations (user_id, requested_at)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET requested_at = excluded.requested_at
            """,
            (user_id, now_ist().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def clear_pending_delete(db_path: str | Path, user_id: str) -> None:
    conn = _connect(db_path)
    try:
        conn.execute(
            "DELETE FROM pending_delete_confirmations WHERE user_id = ?",
            (user_id,),
        )
        conn.commit()
    finally:
        conn.close()


def is_delete_command(text: str) -> bool:
    return _norm(text) in _DELETE_CMDS


def handle_pending_delete_step(
    db_path: str | Path,
    user_id: str,
    message: str,
    *,
    output_dir: str | Path | None = None,
) -> CommandOutput | None:
    """Handle delete request or pending confirmation. Returns None if unrelated to deletion."""
    cmd = _norm(message)

    if has_pending_delete(db_path, user_id):
        if cmd in _DELETE_CONFIRM_CMDS:
            clear_pending_delete(db_path, user_id)
            result = delete_user_data(user_id, db_path=db_path, output_dir=output_dir)
            reply = (
                "Aapka data delete kar diya gaya hai:\n"
                f"- Saved entries: {result['deleted_ledger_entries']}\n"
                f"- Pending drafts: {result['deleted_drafts']}\n"
                f"- Consent records: {result['deleted_consents']}\n"
                f"- Files: {len(result['deleted_files'])}\n"
                "Dobara shuru karne ke liye message bhejkar naya consent dein."
            )
            return CommandOutput(status="data_deleted", reply=reply)
        if cmd in _CANCEL_CMDS:
            clear_pending_delete(db_path, user_id)
            return CommandOutput(status="cancelled", reply=DELETE_CANCELLED_HI)
        # Unrelated message clears pending delete so nothing is ever erased accidentally.
        clear_pending_delete(db_path, user_id)
        return None

    if cmd in _DELETE_CMDS:
        set_pending_delete(db_path, user_id)
        return CommandOutput(
            status="delete_confirmation_required",
            reply=DELETE_CONFIRM_PROMPT_HI,
        )
    return None


def _format_summary_reply(summary: dict[str, Any], insight: dict[str, Any] | None) -> str:
    if summary.get("entry_count", 0) == 0:
        return (
            "Abhi aapke paas koi saved entry nahi hai. "
            'Pehle kuch bikri ya kharcha bhejkar "haan" se save karein.\n'
            "(Note: Yeh records self-reported hain, verified nahi.)"
        )

    lines = [
        f"Hisaab Summary ({summary.get('period_start')} se {summary.get('period_end')}):",
        f"- Din record kiye gaye: {summary.get('days_recorded')}",
        f"- Kul Bikri: ₹{summary.get('total_sales_inr')}",
        f"- Kul Kharcha: ₹{summary.get('total_expenses_inr')}",
        f"- Bachat (Net): ₹{summary.get('net_profit_inr')}",
    ]
    best = summary.get("best_sellers") or []
    if best:
        top_text = ", ".join(f"{b['item']} (₹{b['revenue_inr']})" for b in best[:3])
        lines.append(f"- Top items: {top_text}")
    if insight and insight.get("message_hi"):
        lines.append(f"- Weekly note: {insight['message_hi']}")
    lines.append(f"({summary.get('data_status', 'self-reported, not verified')})")
    return "\n".join(lines)


def _format_schemes_reply(result: dict[str, Any]) -> str:
    lines = ["Sarkari Yojana & Registration jankari:"]
    for match in result.get("matches", []):
        status_raw = match.get("status", "needs_more_info")
        if status_raw == "may_be_eligible":
            badge = "May be eligible (patrata ho sakti hai)"
        elif status_raw == "not_eligible":
            badge = "Not eligible"
        else:
            badge = "Aur jankari chahiye"
        lines.append(
            f"- {match['name']}: {badge}\n"
            f"  Wajah: {match['reason']}\n"
            f"  Source: {match['official_source_url']}"
        )
    questions = result.get("questions_for_user") or []
    if questions:
        lines.append("Jankari ke liye sawal: " + " ".join(questions[:2]))
    lines.append(
        result.get(
            "disclaimer",
            "Self-reported records, not verified. Rules indicate whether you may be eligible; approval is never guaranteed.",
        )
    )
    return "\n".join(lines)


def _format_loan_reply(result: dict[str, Any]) -> str:
    fields = result.get("fields", {})
    lines = [
        f"{result.get('loan_type', 'PMMY Mudra (draft)')}:",
        f"- Period: {fields.get('period_start')} se {fields.get('period_end')} ({fields.get('days_recorded', 0)} din)",
        f"- Reported Bikri: ₹{fields.get('reported_sales_inr', 0)}",
        f"- Reported Kharcha: ₹{fields.get('reported_expenses_inr', 0)}",
        f"- Reported Net: ₹{fields.get('reported_net_inr', 0)}",
    ]
    if result.get("category"):
        lines.append(f"- Category: {result['category']}")
    missing = result.get("missing_fields") or []
    if missing:
        lines.append("- Abhi ye details chahiye: " + ", ".join(missing))
    docs = result.get("required_documents") or []
    if docs:
        lines.append("- Zaroori documents (checklist): " + ", ".join(docs[:4]))
    if result.get("official_source_url"):
        lines.append(f"- Official source: {result['official_source_url']}")
    lines.append(
        result.get(
            "disclaimer",
            "Draft based on self-reported, unverified records. Not an official submission or loan approval guarantee.",
        )
    )
    return "\n".join(lines)


def handle_post_consent_command(
    db_path: str | Path,
    user_id: str,
    message: str,
    *,
    reference_date: date | None = None,
    output_dir: str | Path | None = None,
) -> CommandOutput | None:
    """Handle summary/passport/scheme/loan commands using Member B's functions."""
    cmd = _norm(message)

    if cmd in _SUMMARY_CMDS:
        summary = get_summary(user_id, db_path=db_path)
        insight = weekly_insight(user_id, db_path=db_path, reference_date=reference_date)
        return CommandOutput(status="command_result", reply=_format_summary_reply(summary, insight))

    if cmd in _PASSPORT_CMDS:
        try:
            passport = build_passport(user_id, db_path=db_path, output_dir=output_dir)
        except RuntimeError:
            return CommandOutput(
                status="command_result",
                reply="Abhi PDF banane mein dikkat aayi (browser/font uplabdh nahi). Please baad mein try karein.",
            )
        reply = (
            "Aapka Business Passport PDF tayyar hai!\n"
            f"- Period: {passport.get('period_start')} se {passport.get('period_end')} "
            f"({passport.get('days_recorded', 0)} din)\n"
            f"- {passport.get('disclaimer', 'Self-reported records, not independently verified.')}"
        )
        return CommandOutput(
            status="command_result",
            reply=reply,
            document_path=passport.get("pdf_path"),
        )

    if cmd in _SCHEME_CMDS:
        result = match_schemes(user_id, db_path=db_path)
        return CommandOutput(status="command_result", reply=_format_schemes_reply(result))

    if cmd in _LOAN_CMDS:
        result = draft_loan(user_id, db_path=db_path, output_dir=output_dir)
        return CommandOutput(status="command_result", reply=_format_loan_reply(result))

    return None

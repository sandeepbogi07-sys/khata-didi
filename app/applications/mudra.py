"""Draft PMMY Mudra loan application builder (Phase 5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.passport._common import (
    DEFAULT_OUTPUT_DIR,
    reject_forbidden_pii,
    resolve_db_path,
    safe_file_stem,
    validate_user_id,
)
from app.passport.summary import get_summary

_OFFICIAL_SOURCE_URL = "https://www.myscheme.gov.in/schemes/pmmy"
_DATE_CHECKED = "2026-12-21"
_DISCLAIMER = (
    "Draft based on self-reported, unverified records. Not an official submission "
    "or loan approval guarantee."
)

_SHISHU_DOCUMENTS = [
    "Proof of identity (submit directly to bank/portal — e.g. Voter ID, Driving Licence, PAN, Aadhaar, or Passport; NOT collected by Khata Didi)",
    "Proof of residence (utility bill, bank statement/passbook, Voter ID, Aadhaar, or municipal certificate)",
    "2 recent coloured passport-size photographs (not older than 6 months)",
    "Quotation of machinery/items to be purchased (if applicable)",
    "Proof of business identity/address or local licence/registration (e.g. Udyam/FSSAI, if available)",
]

_KISHORE_TARUN_EXTRA_DOCUMENTS = [
    "Proof of category (SC/ST/OBC/Minority), if applicable",
    "Last 2 years balance sheet / financial statements (for existing enterprises) or project report (for new units)",
    "Income Tax Returns (ITR) / sales tax returns, wherever applicable",
    "Current-year business performance details / estimates",
]


def _classify_mudra_category(requested_amount_inr: int | float | None) -> tuple[str | None, str | None]:
    if requested_amount_inr is None:
        return None, None
    amt = float(requested_amount_inr)
    if amt <= 50_000:
        return "Shishu", None
    if amt <= 500_000:
        return "Kishore", None
    if amt <= 1_000_000:
        return "Tarun", None
    if amt <= 2_000_000:
        return (
            "Tarun Plus",
            "Tarun Plus (above ₹10 lakh to ₹20 lakh) applies only if a prior Tarun loan was successfully repaid in full.",
        )
    return None, "Requested amount exceeds the PMMY Tarun Plus maximum of ₹20,00,000."


def _render_draft_markdown(draft: dict[str, Any]) -> str:
    fields = draft["fields"]
    lines = [
        "# PMMY Mudra Loan Application — DRAFT",
        "",
        f"> **Disclaimer:** {draft['disclaimer']}",
        "> **Privacy:** Khata Didi does not collect or store Aadhaar or PAN numbers.",
        "",
        f"- **Loan Type:** {draft['loan_type']}",
        f"- **Suggested Category:** {draft['category'] or '(blank — specify requested loan amount)'}",
        f"- **Official Source:** {draft['official_source_url']} (checked {draft['date_checked']})",
        "",
        "## Application Fields (Unknown Fields Left Blank)",
        "",
        "| Field | Value |",
        "| --- | --- |",
    ]
    for key, val in fields.items():
        display = "" if val is None else str(val)
        lines.append(f"| `{key}` | {display} |")

    if draft.get("category_note"):
        lines.extend(["", f"**Category Note:** {draft['category_note']}"])

    lines.extend(["", "## Missing Fields to Complete Before Applying"])
    if draft["missing_fields"]:
        lines.extend(f"- `{item}`" for item in draft["missing_fields"])
    else:
        lines.append("- None")

    lines.extend(["", "## Documents You Must Still Provide Directly to the Lender"])
    lines.extend(f"- {doc}" for doc in draft["required_documents"])
    lines.append("")
    return "\n".join(lines)


def draft_loan(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    profile: dict[str, Any] | None = None,
    requested_amount_inr: int | float | None = None,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build a draft PMMY Mudra loan application from ledger figures for user_id.

    See docs/interfaces.md for the full input/output/error contract.
    """
    cleaned_user_id = validate_user_id(user_id)
    reject_forbidden_pii(profile)

    if requested_amount_inr is not None:
        if isinstance(requested_amount_inr, bool) or float(requested_amount_inr) <= 0:
            raise ValueError("requested_amount_inr must be a positive number")

    prof = profile or {}
    target_db = resolve_db_path(db_path)
    summary = get_summary(cleaned_user_id, db_path=target_db)

    effective_requested = requested_amount_inr
    if effective_requested is None and prof.get("requested_loan_inr") is not None:
        raw_req = prof["requested_loan_inr"]
        if isinstance(raw_req, bool) or float(raw_req) <= 0:
            raise ValueError("requested_loan_inr must be a positive number")
        effective_requested = raw_req

    category, category_note = _classify_mudra_category(effective_requested)

    def _blank_if_empty(key: str) -> Any:
        val = prof.get(key)
        if isinstance(val, str):
            val = val.strip()
            return val or None
        return val

    span_days = int(summary.get("calendar_span_days") or 0)
    monthly_avg_sales: int | float | None = None
    if span_days >= 28 and summary["total_sales_inr"] > 0:
        monthly_avg_sales = round((float(summary["total_sales_inr"]) / span_days) * 30, 2)

    fields: dict[str, Any] = {
        "applicant_name": _blank_if_empty("applicant_name"),
        "business_name": _blank_if_empty("business_name"),
        "business_type": _blank_if_empty("business_type"),
        "city_or_district": _blank_if_empty("city_or_district"),
        "state": _blank_if_empty("state"),
        "loan_purpose": _blank_if_empty("loan_purpose"),
        "period_start": summary["period_start"],
        "period_end": summary["period_end"],
        "days_recorded": summary["days_recorded"],
        "reported_sales_inr": summary["total_sales_inr"],
        "reported_expenses_inr": summary["total_expenses_inr"],
        "reported_net_inr": summary["net_profit_inr"],
        "estimated_monthly_sales_inr": monthly_avg_sales,
        "requested_amount_inr": effective_requested,
        "bank_branch_preference": _blank_if_empty("bank_branch_preference"),
    }

    missing_fields = [key for key, value in fields.items() if value is None]
    required_documents = list(_SHISHU_DOCUMENTS)
    if category in {"Kishore", "Tarun", "Tarun Plus"} or (
        effective_requested is not None and float(effective_requested) > 50_000
    ):
        required_documents.extend(_KISHORE_TARUN_EXTRA_DOCUMENTS)

    result: dict[str, Any] = {
        "user_id": cleaned_user_id,
        "loan_type": "PMMY Mudra (draft)",
        "category": category,
        "category_note": category_note,
        "fields": fields,
        "missing_fields": missing_fields,
        "required_documents": required_documents,
        "output_path": None,
        "official_source_url": _OFFICIAL_SOURCE_URL,
        "date_checked": _DATE_CHECKED,
        "disclaimer": _DISCLAIMER,
    }

    if output_dir is not None:
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        draft_path = out_dir / f"mudra_draft_{safe_file_stem(cleaned_user_id)}.md"
        draft_path.write_text(_render_draft_markdown(result), encoding="utf-8")
        result["output_path"] = str(draft_path.resolve())

    return result

"""Deterministic government scheme & registration rule matcher (Phase 4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.passport._common import reject_forbidden_pii, resolve_db_path, validate_user_id
from app.passport.summary import get_summary
from app.schemes.retriever import SchemeDocument, load_scheme_documents

_FOOD_KEYWORDS = frozenset(
    {"food", "tiffin", "catering", "kitchen", "bakery", "snacks", "sweet", "tea", "chai", "restaurant", "dabba", "meal", "khana", "bhojan"}
)
_GOODS_KEYWORDS = frozenset(
    {"retail", "shop", "kirana", "grocery", "saree", "garment", "handicraft", "manufacturing", "goods", "store"}
)
_SERVICE_KEYWORDS = frozenset(
    {"service", "services", "tailoring", "stitching", "salon", "beauty", "parlour", "repair", "tutor", "coaching", "tiffin", "catering", "food"}
)

_GST_GOODS_20L_STATES = frozenset(
    {
        "arunachal pradesh",
        "manipur",
        "meghalaya",
        "mizoram",
        "nagaland",
        "puducherry",
        "sikkim",
        "telangana",
        "tripura",
        "uttarakhand",
    }
)
_GST_SERVICES_10L_STATES = frozenset({"manipur", "mizoram", "nagaland", "tripura"})

_DISCLAIMER = (
    "Self-reported records, not verified. Rules indicate whether you may be eligible; "
    "approval is never guaranteed."
)


def _normalize_text(value: Any) -> str:
    return str(value or "").strip().lower()


def _estimate_annual_turnover(
    summary: dict[str, Any],
    profile: dict[str, Any],
) -> tuple[float | None, str]:
    """Return (annual_turnover_inr, basis_label) without inventing figures from tiny data."""
    if profile.get("annual_turnover_inr") is not None:
        raw = profile["annual_turnover_inr"]
        if isinstance(raw, bool) or float(raw) < 0:
            raise ValueError("annual_turnover_inr must be a non-negative number")
        return float(raw), "user-provided annual turnover (self-reported)"

    span = int(summary.get("calendar_span_days") or 0)
    days = int(summary.get("days_recorded") or 0)
    sales = float(summary.get("total_sales_inr") or 0)
    if days >= 14 and span >= 14 and sales > 0:
        projected = round((sales / span) * 365, 2)
        return projected, f"rough annualized estimate from {span}-day span ({days} recorded days; self-reported)"
    return None, "unknown (insufficient ledger history to estimate annual turnover)"


def _infer_is_food(profile: dict[str, Any]) -> bool | None:
    if isinstance(profile.get("is_food_business"), bool):
        return profile["is_food_business"]
    biz_type = _normalize_text(profile.get("business_type"))
    if not biz_type:
        return None
    words = set(biz_type.replace("/", " ").replace("-", " ").replace(",", " ").split())
    if words & _FOOD_KEYWORDS:
        return True
    return False


def _infer_supply_type(profile: dict[str, Any]) -> str | None:
    explicit = _normalize_text(profile.get("supply_type"))
    if explicit in {"goods", "services", "mixed"}:
        return explicit
    biz_type = _normalize_text(profile.get("business_type"))
    if not biz_type:
        return None
    words = set(biz_type.replace("/", " ").replace("-", " ").replace(",", " ").split())
    has_goods = bool(words & _GOODS_KEYWORDS)
    has_service = bool(words & _SERVICE_KEYWORDS)
    if has_goods and has_service:
        return "mixed"
    if has_service:
        return "services"
    if has_goods:
        return "goods"
    return None


def _match_mudra(
    doc: SchemeDocument,
    profile: dict[str, Any],
    summary: dict[str, Any],
) -> dict[str, Any]:
    biz_type = _normalize_text(profile.get("business_type"))
    is_non_farm = profile.get("is_non_farm")
    requested_raw = profile.get("requested_loan_inr")
    missing: list[str] = []

    if not biz_type and is_non_farm is None:
        missing.append("business_type")
    if requested_raw is None:
        missing.append("requested_loan_inr")

    if requested_raw is not None:
        if isinstance(requested_raw, bool) or float(requested_raw) <= 0:
            raise ValueError("requested_loan_inr must be a positive number")
        amount = float(requested_raw)
        if amount <= 50_000:
            tier = "Shishu (up to ₹50,000)"
        elif amount <= 500_000:
            tier = "Kishore (₹50,001 to ₹5,00,000)"
        elif amount <= 1_000_000:
            tier = "Tarun (₹5,00,001 to ₹10,00,000)"
        elif amount <= 2_000_000:
            tier = "Tarun Plus (₹10,00,001 to ₹20,00,000)"
            if profile.get("previous_tarun_repaid") is None:
                missing.append("previous_tarun_repaid")
        else:
            return {
                "scheme_id": doc.scheme_id,
                "name": doc.name,
                "category": doc.category,
                "status": "not_eligible",
                "reason": (
                    f"Requested amount ₹{amount:,.0f} exceeds the PMMY Tarun Plus maximum of ₹20,00,000."
                ),
                "missing_details": missing,
                "official_source_url": doc.official_source_url,
                "date_checked": doc.date_checked,
                "citation": f"{doc.file_path.name} — Loan Categories and Limits",
            }
        if amount > 1_000_000 and profile.get("previous_tarun_repaid") is False:
            return {
                "scheme_id": doc.scheme_id,
                "name": doc.name,
                "category": doc.category,
                "status": "not_eligible",
                "reason": (
                    "Tarun Plus (above ₹10,00,000 to ₹20,00,000) is only for borrowers who previously "
                    "repaid a Tarun loan in full."
                ),
                "missing_details": missing,
                "official_source_url": doc.official_source_url,
                "date_checked": doc.date_checked,
                "citation": f"{doc.file_path.name} — Loan Categories and Limits",
            }
        tier_note = f" Suggested PMMY category: {tier}."
    else:
        tier_note = " Loan category (Shishu/Kishore/Tarun/Tarun Plus) depends on requested loan amount."

    if missing and ("business_type" in missing):
        status = "needs_more_info"
        reason = (
            "Please share your business type to confirm it is an eligible non-farm income-generating activity."
            + tier_note
        )
    elif is_non_farm is False:
        status = "not_eligible"
        reason = "PMMY covers non-farm (and allied agriculture) income-generating micro-enterprises."
    else:
        status = "may_be_eligible"
        days = int(summary.get("days_recorded") or 0)
        reason = (
            f"Based on self-reported details ({days} day(s) recorded), you may be eligible to apply "
            "for a collateral-free PMMY loan through a Member Lending Institution (bank/RRB/SFB/MFI/NBFC)."
            + tier_note
        )

    return {
        "scheme_id": doc.scheme_id,
        "name": doc.name,
        "category": doc.category,
        "status": status,
        "reason": reason,
        "missing_details": missing,
        "official_source_url": doc.official_source_url,
        "date_checked": doc.date_checked,
        "citation": f"{doc.file_path.name} — Written Eligibility Rules",
    }


def _match_udyam(
    doc: SchemeDocument,
    profile: dict[str, Any],
    turnover: float | None,
    turnover_basis: str,
) -> dict[str, Any]:
    missing: list[str] = []
    if profile.get("is_registered_udyam") is True:
        return {
            "scheme_id": doc.scheme_id,
            "name": doc.name,
            "category": doc.category,
            "status": "not_eligible",
            "reason": "You indicated the business is already registered on Udyam.",
            "missing_details": [],
            "official_source_url": doc.official_source_url,
            "date_checked": doc.date_checked,
            "citation": f"{doc.file_path.name} — Overview",
        }

    investment_raw = profile.get("investment_inr")
    if investment_raw is None:
        missing.append("investment_inr")
    if turnover is None:
        missing.append("annual_turnover_inr")
    if not _normalize_text(profile.get("business_type")):
        missing.append("business_type")

    if investment_raw is not None:
        if isinstance(investment_raw, bool) or float(investment_raw) < 0:
            raise ValueError("investment_inr must be a non-negative number")
        inv = float(investment_raw)
    else:
        inv = None

    if turnover is not None and inv is not None:
        if inv <= 25_000_000 and turnover <= 100_000_000:
            tier = "Micro Enterprise"
        elif inv <= 250_000_000 and turnover <= 1_000_000_000:
            tier = "Small Enterprise"
        elif inv <= 1_250_000_000 and turnover <= 5_000_000_000:
            tier = "Medium Enterprise"
        else:
            return {
                "scheme_id": doc.scheme_id,
                "name": doc.name,
                "category": doc.category,
                "status": "not_eligible",
                "reason": "Reported investment or turnover exceeds MSME Medium Enterprise limits (effective April 1, 2025).",
                "missing_details": missing,
                "official_source_url": doc.official_source_url,
                "date_checked": doc.date_checked,
                "citation": f"{doc.file_path.name} — Composite MSME Classification Limits",
            }
        reason = (
            f"You may be eligible for free Udyam Registration as a {tier} "
            f"(turnover basis: {turnover_basis}). Register only on the official portal; "
            "Khata Didi does not collect Aadhaar or PAN."
        )
        status = "may_be_eligible"
    elif turnover is not None and turnover <= 100_000_000:
        status = "may_be_eligible"
        reason = (
            f"Based on {turnover_basis} (₹{turnover:,.0f}), you may be eligible for free Udyam "
            "Micro Enterprise registration if your plant/machinery/equipment investment is ≤ ₹2.5 crore. "
            "Confirm on udyamregistration.gov.in (no fee)."
        )
    else:
        status = "needs_more_info"
        reason = (
            "Share your business type, approximate equipment investment, and annual turnover "
            "to check free Udyam MSME classification (Micro/Small/Medium)."
        )

    return {
        "scheme_id": doc.scheme_id,
        "name": doc.name,
        "category": doc.category,
        "status": status,
        "reason": reason,
        "missing_details": missing,
        "official_source_url": doc.official_source_url,
        "date_checked": doc.date_checked,
        "citation": f"{doc.file_path.name} — Composite MSME Classification Limits",
    }


def _match_fssai(
    doc: SchemeDocument,
    profile: dict[str, Any],
    turnover: float | None,
    turnover_basis: str,
) -> dict[str, Any]:
    if profile.get("has_fssai") is True:
        return {
            "scheme_id": doc.scheme_id,
            "name": doc.name,
            "category": doc.category,
            "status": "not_eligible",
            "reason": "You indicated the business already holds an FSSAI registration/licence.",
            "missing_details": [],
            "official_source_url": doc.official_source_url,
            "date_checked": doc.date_checked,
            "citation": f"{doc.file_path.name} — Overview",
        }

    is_food = _infer_is_food(profile)
    missing: list[str] = []
    if is_food is None:
        missing.append("business_type")
        return {
            "scheme_id": doc.scheme_id,
            "name": doc.name,
            "category": doc.category,
            "status": "needs_more_info",
            "reason": "FSSAI applies only to food businesses. Please share your business type (e.g. tiffin, bakery, tailoring).",
            "missing_details": missing,
            "official_source_url": doc.official_source_url,
            "date_checked": doc.date_checked,
            "citation": f"{doc.file_path.name} — Written Eligibility Rules",
        }

    if is_food is False:
        return {
            "scheme_id": doc.scheme_id,
            "name": doc.name,
            "category": doc.category,
            "status": "not_eligible",
            "reason": "Based on the stated non-food business type, FSSAI registration is generally not required.",
            "missing_details": [],
            "official_source_url": doc.official_source_url,
            "date_checked": doc.date_checked,
            "citation": f"{doc.file_path.name} — Written Eligibility Rules",
        }

    if profile.get("is_ecommerce_food") is True:
        return {
            "scheme_id": doc.scheme_id,
            "name": doc.name,
            "category": doc.category,
            "status": "may_be_eligible",
            "reason": "E-commerce food operators may require an FSSAI Central Licence regardless of turnover. Verify on FoSCoS.",
            "missing_details": [],
            "official_source_url": doc.official_source_url,
            "date_checked": doc.date_checked,
            "citation": f"{doc.file_path.name} — Revised Annual Turnover Thresholds",
        }

    if turnover is None:
        missing.append("annual_turnover_inr")
        return {
            "scheme_id": doc.scheme_id,
            "name": doc.name,
            "category": doc.category,
            "status": "needs_more_info",
            "reason": (
                "Food businesses generally require FSSAI registration/licence. Under the April 1, 2026 "
                "revision, turnover up to ₹1.5 crore falls under Basic Registration (Form A). Share "
                "estimated annual turnover to identify the likely tier."
            ),
            "missing_details": missing,
            "official_source_url": doc.official_source_url,
            "date_checked": doc.date_checked,
            "citation": f"{doc.file_path.name} — Revised Annual Turnover Thresholds",
        }

    if turnover <= 15_000_000:
        tier = "FSSAI Basic Registration (Form A, up to ₹1.5 crore/year)"
    elif turnover <= 500_000_000:
        tier = "FSSAI State Licence (Form B, above ₹1.5 crore to ₹50 crore/year)"
    else:
        tier = "FSSAI Central Licence (Form B, above ₹50 crore/year)"

    return {
        "scheme_id": doc.scheme_id,
        "name": doc.name,
        "category": doc.category,
        "status": "may_be_eligible",
        "reason": (
            f"As a food business with ₹{turnover:,.0f} ({turnover_basis}), you may be eligible for "
            f"{tier}. Verify final category on FoSCoS."
        ),
        "missing_details": [],
        "official_source_url": doc.official_source_url,
        "date_checked": doc.date_checked,
        "citation": f"{doc.file_path.name} — Revised Annual Turnover Thresholds",
    }


def _match_gst(
    doc: SchemeDocument,
    profile: dict[str, Any],
    turnover: float | None,
    turnover_basis: str,
) -> dict[str, Any]:
    missing: list[str] = []
    state = _normalize_text(profile.get("state"))
    supply_type = _infer_supply_type(profile)
    interstate = profile.get("interstate_sales")

    if interstate is True:
        return {
            "scheme_id": doc.scheme_id,
            "name": doc.name,
            "category": doc.category,
            "status": "may_be_eligible",
            "reason": (
                "Inter-state taxable supplies may require compulsory GST registration under Section 24 "
                "regardless of turnover. Confirm on gst.gov.in."
            ),
            "missing_details": [],
            "official_source_url": doc.official_source_url,
            "date_checked": doc.date_checked,
            "citation": f"{doc.file_path.name} — Compulsory Registration",
        }

    if not supply_type:
        missing.append("business_type")
    if not state:
        missing.append("state")
    if turnover is None:
        missing.append("annual_turnover_inr")

    if missing:
        return {
            "scheme_id": doc.scheme_id,
            "name": doc.name,
            "category": doc.category,
            "status": "needs_more_info",
            "reason": (
                "GST threshold depends on business/supply type (goods vs services), state, and "
                "annual aggregate turnover (₹10L/₹20L/₹40L). Please share the missing details."
            ),
            "missing_details": missing,
            "official_source_url": doc.official_source_url,
            "date_checked": doc.date_checked,
            "citation": f"{doc.file_path.name} — Threshold Limits",
        }

    assert turnover is not None
    if supply_type == "goods":
        threshold = 2_000_000 if state in _GST_GOODS_20L_STATES else 4_000_000
    else:
        threshold = 1_000_000 if state in _GST_SERVICES_10L_STATES else 2_000_000

    if turnover >= threshold:
        status = "may_be_eligible"
        reason = (
            f"Estimated turnover ₹{turnover:,.0f} ({turnover_basis}) meets/exceeds the "
            f"₹{threshold:,.0f} GST threshold for {supply_type} in {profile['state']}. "
            "Registration may be required; confirm on gst.gov.in."
        )
    else:
        status = "not_eligible"
        reason = (
            f"Estimated turnover ₹{turnover:,.0f} ({turnover_basis}) is below the "
            f"₹{threshold:,.0f} GST mandatory threshold for intra-state {supply_type} in "
            f"{profile['state']} (assuming no compulsory Section 24 cases such as inter-state/e-commerce supplies)."
        )

    return {
        "scheme_id": doc.scheme_id,
        "name": doc.name,
        "category": doc.category,
        "status": status,
        "reason": reason,
        "missing_details": [],
        "official_source_url": doc.official_source_url,
        "date_checked": doc.date_checked,
        "citation": f"{doc.file_path.name} — Threshold Limits",
    }


def match_schemes(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    profile: dict[str, Any] | None = None,
    schemes_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Match user_id against official documented schemes and registrations using Python rules.

    See docs/interfaces.md for the full input/output/error contract.
    """
    cleaned_user_id = validate_user_id(user_id)
    reject_forbidden_pii(profile)
    prof = profile or {}

    target_db = resolve_db_path(db_path)
    summary = get_summary(cleaned_user_id, db_path=target_db)
    docs = load_scheme_documents(schemes_dir)
    turnover, turnover_basis = _estimate_annual_turnover(summary, prof)

    matches = [
        _match_mudra(docs["pmmy_mudra"], prof, summary),
        _match_udyam(docs["udyam_msme"], prof, turnover, turnover_basis),
        _match_fssai(docs["fssai_registration"], prof, turnover, turnover_basis),
        _match_gst(docs["gst_registration"], prof, turnover, turnover_basis),
    ]

    all_missing = sorted({field for m in matches for field in m["missing_details"]})
    question_map = {
        "business_type": "What type of business do you run (for example: tiffin/food, tailoring, retail shop, beauty salon)?",
        "state": "Which state or Union Territory does your business operate in?",
        "annual_turnover_inr": "What is your approximate annual sales turnover in INR?",
        "investment_inr": "What is your approximate investment in equipment/machinery in INR?",
        "requested_loan_inr": "How much Mudra loan amount (in INR) are you considering?",
        "previous_tarun_repaid": "Have you previously taken and fully repaid a PMMY Tarun loan?",
    }
    questions = [question_map[k] for k in all_missing if k in question_map]

    return {
        "user_id": cleaned_user_id,
        "disclaimer": _DISCLAIMER,
        "matches": matches,
        "questions_for_user": questions,
        "turnover_estimate_inr": turnover,
        "turnover_basis": turnover_basis,
        "self_reported": True,
    }

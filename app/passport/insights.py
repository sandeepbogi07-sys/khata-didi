"""Weekly Hindi data-backed insight generator (Phase 6)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.config import today_ist
from app.passport._common import resolve_db_path, validate_user_id
from app.passport.summary import get_summary

_MIN_DAYS_FOR_INSIGHT = 3
_MIN_ENTRIES_FOR_INSIGHT = 3
_WEEKDAY_HI = {
    "Monday": "सोमवार",
    "Tuesday": "मंगलवार",
    "Wednesday": "बुधवार",
    "Thursday": "गुरुवार",
    "Friday": "शुक्रवार",
    "Saturday": "शनिवार",
    "Sunday": "रविवार",
}
_DISCLAIMER = "Self-reported records, not verified."


def _inr_str(amount: int | float) -> str:
    if isinstance(amount, float) and not amount.is_integer():
        return f"₹{amount:,.2f}"
    return f"₹{int(round(amount)):,}"


def weekly_insight(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Return one short Hindi insight calculated strictly from user_id's own data.

    Returns has_insight=False with no invented advice when data is insufficient.
    See docs/interfaces.md for the full input/output/error contract.
    """
    cleaned_user_id = validate_user_id(user_id)
    ref_date = reference_date if reference_date is not None else today_ist()
    window_start = ref_date - timedelta(days=6)

    target_db = resolve_db_path(db_path)
    summary = get_summary(
        cleaned_user_id,
        db_path=target_db,
        start_date=window_start,
        end_date=ref_date,
    )

    days_recorded = int(summary["days_recorded"])
    entry_count = int(summary["entry_count"])
    total_sales = float(summary["total_sales_inr"])
    total_expenses = float(summary["total_expenses_inr"])

    if days_recorded < _MIN_DAYS_FOR_INSIGHT or entry_count < _MIN_ENTRIES_FOR_INSIGHT:
        return {
            "user_id": cleaned_user_id,
            "language": "hi",
            "has_insight": False,
            "message_hi": (
                f"पिछले 7 दिनों में केवल {days_recorded} दिन का डेटा दर्ज है। "
                "सही सुझाव के लिए कम से कम 3 दिन की बिक्री या खर्च दर्ज करें।"
            ),
            "period_start": window_start.isoformat(),
            "period_end": ref_date.isoformat(),
            "days_recorded": days_recorded,
            "metric_basis": None,
            "disclaimer": _DISCLAIMER,
        }

    # Priority 1: Top-selling item share if there are sales and >= 1 item.
    best_sellers = summary.get("best_sellers") or []
    if best_sellers and total_sales > 0:
        top = best_sellers[0]
        top_rev = float(top["revenue_inr"])
        share_pct = int(round((top_rev / total_sales) * 100))
        if share_pct >= 40:
            message_hi = (
                f"पिछले 7 दिनों में '{top['item']}' से सबसे ज़्यादा {_inr_str(top_rev)} "
                f"(कुल बिक्री का {share_pct}%) आए — इसका स्टॉक और तैयारी समय पर रखें।"
            )
            return {
                "user_id": cleaned_user_id,
                "language": "hi",
                "has_insight": True,
                "message_hi": message_hi,
                "period_start": window_start.isoformat(),
                "period_end": ref_date.isoformat(),
                "days_recorded": days_recorded,
                "metric_basis": {
                    "type": "top_item_share",
                    "item": top["item"],
                    "item_revenue_inr": top["revenue_inr"],
                    "total_sales_inr": summary["total_sales_inr"],
                    "share_percent": share_pct,
                },
                "disclaimer": _DISCLAIMER,
            }

    # Priority 2: Best weekday sales.
    active_weekdays = [w for w in summary["weekday_patterns"] if w["sales_inr"] > 0]
    if active_weekdays:
        best_wd = max(active_weekdays, key=lambda w: w["sales_inr"])
        wd_hi = _WEEKDAY_HI.get(best_wd["weekday"], best_wd["weekday"])
        message_hi = (
            f"इस सप्ताह {wd_hi} को सबसे ज़्यादा {_inr_str(best_wd['sales_inr'])} "
            "की बिक्री दर्ज हुई। इस दिन की तैयारी पहले से रखें।"
        )
        return {
            "user_id": cleaned_user_id,
            "language": "hi",
            "has_insight": True,
            "message_hi": message_hi,
            "period_start": window_start.isoformat(),
            "period_end": ref_date.isoformat(),
            "days_recorded": days_recorded,
            "metric_basis": {
                "type": "best_weekday",
                "weekday": best_wd["weekday"],
                "weekday_sales_inr": best_wd["sales_inr"],
                "total_sales_inr": summary["total_sales_inr"],
            },
            "disclaimer": _DISCLAIMER,
        }

    # Priority 3: Only expenses recorded (no sales).
    return {
        "user_id": cleaned_user_id,
        "language": "hi",
        "has_insight": True,
        "message_hi": (
            f"पिछले 7 दिनों में कुल {_inr_str(total_expenses)} का खर्च दर्ज हुआ, "
            "पर बिक्री दर्ज नहीं है। सही बचत देखने के लिए रोज़ की बिक्री भी जोड़ें।"
        ),
        "period_start": window_start.isoformat(),
        "period_end": ref_date.isoformat(),
        "days_recorded": days_recorded,
        "metric_basis": {
            "type": "expenses_only",
            "total_expenses_inr": summary["total_expenses_inr"],
            "total_sales_inr": 0,
        },
        "disclaimer": _DISCLAIMER,
    }

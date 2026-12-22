"""Deterministic Python-only business summary calculations (Phase 2)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.ledger.models import LedgerEntry, decimal_to_json_number, to_decimal_inr
from app.passport._common import fetch_user_entries, resolve_db_path, validate_user_id

_WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
_ZERO = Decimal("0.00")
_MIN_DAYS_FOR_SUFFICIENT_DATA = 7
_MIN_DAYS_FOR_SEASONALITY = 365


def _money(value: Decimal) -> int | float:
    return decimal_to_json_number(value)


def _normalize_item_costs(item_unit_costs: dict[str, int | float | Decimal] | None) -> dict[str, Decimal]:
    if not item_unit_costs:
        return {}
    normalized: dict[str, Decimal] = {}
    for item_name, raw_cost in item_unit_costs.items():
        key = str(item_name).strip().lower()
        if not key:
            continue
        dec = to_decimal_inr(raw_cost)
        if dec < 0:
            raise ValueError(f"Unit cost for {item_name!r} cannot be negative")
        normalized[key] = dec
    return normalized


def summarize_entries(
    user_id: str,
    entries: list[LedgerEntry],
    *,
    item_unit_costs: dict[str, int | float | Decimal] | None = None,
) -> dict[str, Any]:
    """Compute all business summary metrics strictly in Python from LedgerEntry objects."""
    cleaned_user_id = validate_user_id(user_id)
    user_entries = [entry for entry in entries if entry.user_id == cleaned_user_id]
    cost_lookup = _normalize_item_costs(item_unit_costs)

    if not user_entries:
        return {
            "user_id": cleaned_user_id,
            "period_start": None,
            "period_end": None,
            "days_recorded": 0,
            "calendar_span_days": 0,
            "entry_count": 0,
            "total_sales_inr": 0,
            "total_expenses_inr": 0,
            "net_profit_inr": 0,
            "monthly_totals": [],
            "best_sellers": [],
            "weekday_patterns": [
                {
                    "weekday": name,
                    "sales_inr": 0,
                    "expenses_inr": 0,
                    "net_inr": 0,
                    "days_recorded": 0,
                    "avg_daily_sales_inr": 0,
                }
                for name in _WEEKDAY_NAMES
            ],
            "seasonality_note": (
                "No entries recorded yet; seasonality cannot be determined from short or empty records."
            ),
            "data_status": "self-reported, not verified",
            "insufficient_data": True,
            "missing_info": [
                "No confirmed ledger entries found for this user.",
                "Item unit costs are not recorded, so margins cannot be estimated.",
            ],
        }

    total_sales = _ZERO
    total_expenses = _ZERO
    all_dates: set[date] = set()

    monthly_sales: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    monthly_expenses: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    monthly_dates: dict[str, set[date]] = defaultdict(set)
    monthly_counts: dict[str, int] = defaultdict(int)

    weekday_sales: dict[int, Decimal] = defaultdict(lambda: _ZERO)
    weekday_expenses: dict[int, Decimal] = defaultdict(lambda: _ZERO)
    weekday_dates: dict[int, set[date]] = defaultdict(set)

    # Track best sellers by lowercased key while preserving first display label.
    item_display: dict[str, str] = {}
    item_revenue: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    item_qty: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    item_has_missing_qty: dict[str, bool] = defaultdict(bool)
    item_entry_count: dict[str, int] = defaultdict(int)

    missing_quantity_entries = 0

    for entry in user_entries:
        all_dates.add(entry.date)
        month_key = entry.date.strftime("%Y-%m")
        weekday_idx = entry.date.weekday()
        monthly_dates[month_key].add(entry.date)
        monthly_counts[month_key] += 1
        weekday_dates[weekday_idx].add(entry.date)

        if entry.type == "sale":
            total_sales += entry.amount_inr
            monthly_sales[month_key] += entry.amount_inr
            weekday_sales[weekday_idx] += entry.amount_inr

            key = entry.item.strip().lower()
            item_display.setdefault(key, entry.item.strip())
            item_revenue[key] += entry.amount_inr
            item_entry_count[key] += 1
            if entry.quantity is None:
                item_has_missing_qty[key] = True
                missing_quantity_entries += 1
            else:
                item_qty[key] += Decimal(str(entry.quantity))
        elif entry.type == "expense":
            total_expenses += entry.amount_inr
            monthly_expenses[month_key] += entry.amount_inr
            weekday_expenses[weekday_idx] += entry.amount_inr

    period_start = min(all_dates)
    period_end = max(all_dates)
    days_recorded = len(all_dates)
    calendar_span_days = (period_end - period_start).days + 1

    monthly_totals = []
    for month_key in sorted(monthly_dates):
        m_sales = monthly_sales[month_key]
        m_expenses = monthly_expenses[month_key]
        monthly_totals.append(
            {
                "month": month_key,
                "total_sales_inr": _money(m_sales),
                "total_expenses_inr": _money(m_expenses),
                "net_profit_inr": _money(m_sales - m_expenses),
                "days_recorded": len(monthly_dates[month_key]),
                "entry_count": monthly_counts[month_key],
            }
        )

    best_sellers = []
    for key in sorted(
        item_revenue,
        key=lambda k: (-item_revenue[k], -item_entry_count[k], item_display[k].lower()),
    ):
        revenue = item_revenue[key]
        qty_complete = not item_has_missing_qty[key] and item_qty[key] > 0
        qty_out: int | float | None = None
        if item_qty[key] > 0:
            q_val = float(item_qty[key])
            qty_out = int(q_val) if q_val.is_integer() else round(q_val, 3)

        estimated_cost: int | float | None = None
        estimated_margin: int | float | None = None
        if key in cost_lookup and qty_complete:
            cost_dec = (item_qty[key] * cost_lookup[key]).quantize(Decimal("0.01"))
            margin_dec = revenue - cost_dec
            estimated_cost = _money(cost_dec)
            estimated_margin = _money(margin_dec)
            margin_note = "Estimate only (based on provided unit cost; self-reported)"
        elif key in cost_lookup and not qty_complete:
            margin_note = "Unknown (some sale entries are missing quantity)"
        else:
            margin_note = "Unknown (item cost not recorded)"

        best_sellers.append(
            {
                "item": item_display[key],
                "quantity_sold": qty_out,
                "revenue_inr": _money(revenue),
                "entry_count": item_entry_count[key],
                "estimated_cost_inr": estimated_cost,
                "estimated_margin_inr": estimated_margin,
                "margin_note": margin_note,
            }
        )

    weekday_patterns = []
    for idx, name in enumerate(_WEEKDAY_NAMES):
        w_sales = weekday_sales[idx]
        w_expenses = weekday_expenses[idx]
        w_days = len(weekday_dates[idx])
        avg_sales = (w_sales / Decimal(w_days)) if w_days > 0 else _ZERO
        weekday_patterns.append(
            {
                "weekday": name,
                "sales_inr": _money(w_sales),
                "expenses_inr": _money(w_expenses),
                "net_inr": _money(w_sales - w_expenses),
                "days_recorded": w_days,
                "avg_daily_sales_inr": _money(avg_sales),
            }
        )

    if calendar_span_days < _MIN_DAYS_FOR_SEASONALITY:
        weeks = max(1, round(calendar_span_days / 7))
        seasonality_note = (
            f"Seasonality cannot be determined from {calendar_span_days} days (~{weeks} weeks) "
            "of records. At least 12 months of data are needed to observe seasonal trends."
        )
    else:
        seasonality_note = (
            "Span covers 12+ months, though records are self-reported and unverified."
        )

    missing_info: list[str] = []
    if days_recorded < _MIN_DAYS_FOR_SUFFICIENT_DATA:
        missing_info.append(
            f"Only {days_recorded} day(s) recorded; at least {_MIN_DAYS_FOR_SUFFICIENT_DATA} days recommended."
        )
    if missing_quantity_entries > 0:
        missing_info.append(
            f"{missing_quantity_entries} sale entry/entries are missing quantity."
        )
    if not cost_lookup:
        missing_info.append(
            "Item unit costs are not recorded, so per-item margins are omitted."
        )

    return {
        "user_id": cleaned_user_id,
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "days_recorded": days_recorded,
        "calendar_span_days": calendar_span_days,
        "entry_count": len(user_entries),
        "total_sales_inr": _money(total_sales),
        "total_expenses_inr": _money(total_expenses),
        "net_profit_inr": _money(total_sales - total_expenses),
        "monthly_totals": monthly_totals,
        "best_sellers": best_sellers,
        "weekday_patterns": weekday_patterns,
        "seasonality_note": seasonality_note,
        "data_status": "self-reported, not verified",
        "insufficient_data": days_recorded < _MIN_DAYS_FOR_SUFFICIENT_DATA,
        "missing_info": missing_info,
    }


def get_summary(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    item_unit_costs: dict[str, int | float | Decimal] | None = None,
) -> dict[str, Any]:
    """Return Python-calculated business summary for user_id.

    See docs/interfaces.md for the full input/output/error contract.
    """
    cleaned_user_id = validate_user_id(user_id)
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError("start_date cannot be after end_date")

    target_db = resolve_db_path(db_path)
    entries = fetch_user_entries(
        target_db,
        cleaned_user_id,
        start_date=start_date,
        end_date=end_date,
    )
    return summarize_entries(cleaned_user_id, entries, item_unit_costs=item_unit_costs)

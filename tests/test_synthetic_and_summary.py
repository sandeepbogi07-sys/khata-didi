"""Tests for Phase 1 (synthetic data + loader) and Phase 2 (deterministic summary)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.ledger.db import save_entries
from app.ledger.models import LedgerEntry
from app.passport.summary import get_summary
from app.passport.synthetic_loader import (
    SYNTHETIC_USER_ID,
    load_synthetic_tiffin_data,
)


def test_synthetic_loader_is_repeatable_and_resettable(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"

    first = load_synthetic_tiffin_data(db_path)
    assert first["synthetic"] is True
    assert first["loaded_entries"] > 100
    assert first["skipped_entries"] == 0
    assert SYNTHETIC_USER_ID in first["user_ids"]

    second = load_synthetic_tiffin_data(db_path)
    assert second["loaded_entries"] == 0
    assert second["skipped_entries"] == first["total_in_file"]

    reset_run = load_synthetic_tiffin_data(db_path, reset=True)
    assert reset_run["loaded_entries"] == first["total_in_file"]
    assert reset_run["skipped_entries"] == 0


def test_summary_on_synthetic_six_week_dataset(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    load_synthetic_tiffin_data(db_path)

    # Add another user's entry to prove strict user_id filtering.
    save_entries(
        db_path,
        "other-user",
        [
            LedgerEntry(
                user_id="other-user",
                date=date(2026, 12, 1),
                type="sale",
                item="Tailoring",
                quantity=1,
                amount_inr=Decimal("99999.00"),
            )
        ],
    )

    summary = get_summary(SYNTHETIC_USER_ID, db_path=db_path)
    assert summary["user_id"] == SYNTHETIC_USER_ID
    assert summary["period_start"] == "2026-11-09"
    assert summary["period_end"] == "2026-12-19"
    assert summary["calendar_span_days"] == 41
    assert summary["days_recorded"] == 34
    assert summary["total_sales_inr"] == 74095
    assert summary["total_expenses_inr"] == 29155
    assert summary["net_profit_inr"] == 44940
    assert summary["data_status"] == "self-reported, not verified"
    assert summary["insufficient_data"] is False

    # Monthly totals span Nov and Dec 2026 and sum exactly to overall totals.
    months = [m["month"] for m in summary["monthly_totals"]]
    assert months == ["2026-11", "2026-12"]
    assert sum(m["total_sales_inr"] for m in summary["monthly_totals"]) == summary["total_sales_inr"]
    assert sum(m["total_expenses_inr"] for m in summary["monthly_totals"]) == summary["total_expenses_inr"]
    assert sum(m["net_profit_inr"] for m in summary["monthly_totals"]) == summary["net_profit_inr"]

    # Best sellers: margins must stay None when item costs are not supplied.
    assert summary["best_sellers"][0]["item"] == "Lunch Tiffin"
    assert summary["best_sellers"][0]["estimated_cost_inr"] is None
    assert summary["best_sellers"][0]["estimated_margin_inr"] is None

    # Weekday patterns cover all 7 days and Sunday has 0 recorded days.
    assert len(summary["weekday_patterns"]) == 7
    sunday = next(w for w in summary["weekday_patterns"] if w["weekday"] == "Sunday")
    assert sunday["days_recorded"] == 0
    assert sunday["sales_inr"] == 0

    # Must not claim seasonality from 6 weeks of data.
    assert "cannot be determined" in summary["seasonality_note"].lower()
    assert "12 months" in summary["seasonality_note"].lower()


def test_summary_shows_estimated_margins_only_when_costs_provided(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    load_synthetic_tiffin_data(db_path)

    costs_path = Path("data/synthetic/tiffin_6weeks_item_costs.json")
    unit_costs = json.loads(costs_path.read_text(encoding="utf-8"))["unit_costs_inr"]

    summary = get_summary(SYNTHETIC_USER_ID, db_path=db_path, item_unit_costs=unit_costs)
    lunch = summary["best_sellers"][0]
    assert lunch["item"] == "Lunch Tiffin"
    assert lunch["estimated_cost_inr"] == lunch["quantity_sold"] * unit_costs["Lunch Tiffin"]
    assert lunch["estimated_margin_inr"] == lunch["revenue_inr"] - lunch["estimated_cost_inr"]
    assert "estimate" in lunch["margin_note"].lower()


def test_summary_empty_user_returns_insufficient_data(tmp_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    summary = get_summary("brand-new-user", db_path=db_path)
    assert summary["days_recorded"] == 0
    assert summary["insufficient_data"] is True
    assert summary["total_sales_inr"] == 0
    assert summary["data_status"] == "self-reported, not verified"

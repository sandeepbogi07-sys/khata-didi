"""Deterministic Python-only ledger calculations (never delegated to the LLM)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from app.ledger.models import DailyTotals, LedgerEntry


def calculate_daily_totals(
    entries: Sequence[LedgerEntry],
    user_id: str,
    target_date: date,
) -> DailyTotals:
    """Compute exact sales, expenses, and net totals for one user_id and date."""
    total_sales = Decimal("0.00")
    total_expenses = Decimal("0.00")
    sale_count = 0
    expense_count = 0

    for entry in entries:
        if entry.user_id != user_id or entry.date != target_date:
            continue
        if entry.type == "sale":
            total_sales += entry.amount_inr
            sale_count += 1
        elif entry.type == "expense":
            total_expenses += entry.amount_inr
            expense_count += 1

    return DailyTotals(
        user_id=user_id,
        date=target_date,
        total_sales_inr=total_sales,
        total_expenses_inr=total_expenses,
        net_inr=total_sales - total_expenses,
        entry_count=sale_count + expense_count,
        sale_count=sale_count,
        expense_count=expense_count,
    )

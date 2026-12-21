from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from app.ledger.calculations import calculate_daily_totals
from app.ledger.db import init_db, list_entries_for_date, save_entries
from app.ledger.models import LedgerEntry


def test_daily_totals_calculation_filters_by_user_and_date() -> None:
    day1 = date(2026, 12, 21)
    day2 = date(2026, 12, 20)
    entries = [
        LedgerEntry(
            user_id="didi-1",
            date=day1,
            type="sale",
            item="tiffin",
            quantity=12,
            amount_inr=Decimal("800.50"),
        ),
        LedgerEntry(
            user_id="didi-1",
            date=day1,
            type="expense",
            item="sabzi",
            amount_inr=Decimal("300.25"),
        ),
        LedgerEntry(
            user_id="didi-1",
            date=day1,
            type="sale",
            item="chai",
            quantity=2,
            amount_inr=Decimal("0.10"),
        ),
        LedgerEntry(
            user_id="didi-1",
            date=day1,
            type="sale",
            item="biscuit",
            amount_inr=Decimal("0.20"),
        ),
        # Different user same day — must be excluded
        LedgerEntry(
            user_id="didi-2",
            date=day1,
            type="sale",
            item="saree",
            amount_inr=Decimal("5000.00"),
        ),
        # Same user different day — must be excluded
        LedgerEntry(
            user_id="didi-1",
            date=day2,
            type="expense",
            item="gas",
            amount_inr=Decimal("900.00"),
        ),
    ]

    totals = calculate_daily_totals(entries, user_id="didi-1", target_date=day1)

    assert totals.user_id == "didi-1"
    assert totals.date == day1
    assert totals.total_sales_inr == Decimal("800.80")
    assert totals.total_expenses_inr == Decimal("300.25")
    assert totals.net_inr == Decimal("500.55")
    assert totals.entry_count == 4
    assert totals.sale_count == 3
    assert totals.expense_count == 1

    dumped = totals.model_dump(mode="json")
    assert isinstance(dumped["total_sales_inr"], float)
    assert dumped["total_sales_inr"] == 800.8
    assert isinstance(dumped["total_expenses_inr"], float)
    assert dumped["total_expenses_inr"] == 300.25
    assert isinstance(dumped["net_inr"], float)
    assert dumped["net_inr"] == 500.55


def test_amount_inr_serializes_as_json_number() -> None:
    whole = LedgerEntry(
        user_id="didi-1",
        date=date(2026, 12, 21),
        type="sale",
        item="tiffin",
        quantity=12,
        amount_inr=800,
    )
    frac = LedgerEntry(
        user_id="didi-1",
        date=date(2026, 12, 21),
        type="expense",
        item="doodh",
        amount_inr=62.5,
    )

    whole_json = whole.model_dump(mode="json")
    frac_json = frac.model_dump(mode="json")

    assert type(whole_json["amount_inr"]) is int
    assert whole_json["amount_inr"] == 800
    assert type(frac_json["amount_inr"]) is float
    assert frac_json["amount_inr"] == 62.5


def test_sqlite_round_trip_isolated_by_user_id(tmp_path: Path) -> None:
    db_path = tmp_path / "test_ledger.db"
    init_db(db_path)
    day = date(2026, 12, 21)

    save_entries(
        db_path,
        "didi-1",
        [
            LedgerEntry(
                user_id="didi-1",
                date=day,
                type="sale",
                item="tiffin",
                quantity=12,
                amount_inr=800,
            ),
            LedgerEntry(
                user_id="didi-1",
                date=day,
                type="expense",
                item="sabzi",
                amount_inr=300,
            ),
        ],
    )
    save_entries(
        db_path,
        "didi-2",
        [
            LedgerEntry(
                user_id="didi-2",
                date=day,
                type="sale",
                item="papad",
                quantity=5,
                amount_inr=250.5,
            )
        ],
    )

    didi1_entries = list_entries_for_date(db_path, "didi-1", day)
    didi2_entries = list_entries_for_date(db_path, "didi-2", day)

    assert len(didi1_entries) == 2
    assert didi1_entries[0].quantity == 12
    assert didi1_entries[0].amount_inr == Decimal("800.00")
    assert didi1_entries[1].amount_inr == Decimal("300.00")

    assert len(didi2_entries) == 1
    assert didi2_entries[0].item == "papad"
    assert didi2_entries[0].amount_inr == Decimal("250.50")

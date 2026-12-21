"""Pydantic schemas for ledger entries and deterministic daily totals."""

from __future__ import annotations

from datetime import date as dt_date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, PlainSerializer, field_validator

EntryType = Literal["sale", "expense"]

_TWO_DP = Decimal("0.01")


def to_decimal_inr(value: Any) -> Decimal:
    """Parse a finite numeric value into a Decimal quantized to 2 decimal places."""
    if isinstance(value, bool):
        raise ValueError("amount_inr cannot be a boolean")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float)):
        dec = Decimal(str(value))
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("amount_inr cannot be empty")
        try:
            dec = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid amount_inr: {value!r}") from exc
    else:
        raise ValueError(f"Invalid amount_inr type: {type(value).__name__}")

    if not dec.is_finite():
        raise ValueError("amount_inr must be finite")
    return dec.quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def decimal_to_json_number(value: Decimal) -> int | float:
    """Serialize Decimal INR values as JSON numbers (int when whole, else float)."""
    quantized = value.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if quantized == quantized.to_integral_value():
        return int(quantized)
    return float(quantized)


def inr_to_paise(value: Decimal) -> int:
    """Convert a Decimal INR amount into exact integer paise for SQLite storage."""
    quantized = value.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    return int((quantized * 100).to_integral_exact())


def paise_to_inr(paise: int) -> Decimal:
    """Convert integer paise from SQLite back into a quantized Decimal INR amount."""
    return (Decimal(paise) / Decimal(100)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


MoneyINR = Annotated[
    Decimal,
    PlainSerializer(decimal_to_json_number, return_type=int | float, when_used="json"),
]


class LedgerEntry(BaseModel):
    """Confirmed or candidate-validated ledger entry."""

    model_config = ConfigDict(extra="forbid")

    user_id: str
    date: dt_date
    type: EntryType
    item: str
    quantity: int | float | None = None
    amount_inr: MoneyINR

    @field_validator("user_id", mode="before")
    @classmethod
    def _validate_user_id(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("user_id must be a non-empty string")
        return value.strip()

    @field_validator("item", mode="before")
    @classmethod
    def _validate_item(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("item must be a non-empty string")
        return value.strip()

    @field_validator("quantity", mode="before")
    @classmethod
    def _validate_quantity(cls, value: Any) -> int | float | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("quantity cannot be a boolean")
        if isinstance(value, (int, float)):
            num = value
        elif isinstance(value, str) and value.strip():
            try:
                num = float(value.strip())
            except ValueError as exc:
                raise ValueError(f"Invalid quantity: {value!r}") from exc
        else:
            raise ValueError(f"Invalid quantity: {value!r}")

        if num <= 0:
            raise ValueError("quantity must be greater than 0")
        if float(num).is_integer():
            return int(num)
        return float(num)

    @field_validator("amount_inr", mode="before")
    @classmethod
    def _validate_amount(cls, value: Any) -> Decimal:
        dec = to_decimal_inr(value)
        if dec <= 0:
            raise ValueError("amount_inr must be greater than 0")
        return dec


class DailyTotals(BaseModel):
    """Deterministic daily totals calculated strictly in Python."""

    model_config = ConfigDict(extra="forbid")

    user_id: str
    date: dt_date
    total_sales_inr: MoneyINR
    total_expenses_inr: MoneyINR
    net_inr: MoneyINR
    entry_count: int
    sale_count: int
    expense_count: int

    @field_validator("total_sales_inr", "total_expenses_inr", "net_inr", mode="before")
    @classmethod
    def _validate_totals_decimal(cls, value: Any) -> Decimal:
        return to_decimal_inr(value)

"""Repeatable loader for clearly labelled 6-week synthetic tiffin ledger data."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from app.ledger.db import connect, init_db, save_entries
from app.ledger.models import LedgerEntry
from app.passport._common import resolve_db_path

SYNTHETIC_USER_ID = "synthetic-tiffin-didi-001"
DEFAULT_SYNTHETIC_CSV = (
    Path(__file__).resolve().parent.parent.parent
    / "data"
    / "synthetic"
    / "tiffin_6weeks_synthetic.csv"
)

_EXPECTED_COLUMNS = ("user_id", "date", "type", "item", "quantity", "amount_inr")


def read_synthetic_entries(csv_path: str | Path | None = None) -> list[LedgerEntry]:
    """Read and validate synthetic CSV rows into LedgerEntry objects."""
    path = Path(csv_path) if csv_path is not None else DEFAULT_SYNTHETIC_CSV
    if not path.is_file():
        raise FileNotFoundError(f"Synthetic dataset not found: {path}")

    entries: list[LedgerEntry] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = tuple(reader.fieldnames or ())
        if fieldnames != _EXPECTED_COLUMNS:
            raise ValueError(
                f"Expected CSV columns {_EXPECTED_COLUMNS}, got {fieldnames}"
            )
        for row in reader:
            raw_qty = (row.get("quantity") or "").strip()
            entries.append(
                LedgerEntry(
                    user_id=row["user_id"],
                    date=row["date"],
                    type=row["type"],
                    item=row["item"],
                    quantity=raw_qty if raw_qty else None,
                    amount_inr=row["amount_inr"],
                )
            )
    return entries


def load_synthetic_tiffin_data(
    db_path: str | Path | None = None,
    *,
    csv_path: str | Path | None = None,
    reset: bool = False,
) -> dict[str, Any]:
    """Idempotently load the 6-week synthetic tiffin dataset into SQLite.

    If reset=False and rows already exist for the dataset's user_id(s), no rows are
    duplicated. If reset=True, only those synthetic user_id(s) are cleared and reloaded.
    """
    target_db = resolve_db_path(db_path)
    entries = read_synthetic_entries(csv_path)
    user_ids = sorted({entry.user_id for entry in entries})
    init_db(target_db)

    with connect(target_db) as conn:
        existing_counts = {
            uid: int(
                conn.execute(
                    "SELECT COUNT(*) FROM ledger_entries WHERE user_id = ?",
                    (uid,),
                ).fetchone()[0]
            )
            for uid in user_ids
        }
        if reset:
            for uid in user_ids:
                conn.execute("DELETE FROM ledger_entries WHERE user_id = ?", (uid,))
            existing_counts = {uid: 0 for uid in user_ids}

    loaded_count = 0
    skipped_count = 0
    for uid in user_ids:
        uid_entries = [entry for entry in entries if entry.user_id == uid]
        if existing_counts[uid] > 0:
            skipped_count += len(uid_entries)
            continue
        save_entries(target_db, uid, uid_entries)
        loaded_count += len(uid_entries)

    return {
        "synthetic": True,
        "label": "SYNTHETIC / FAKE DATA — NOT A REAL BUSINESS",
        "user_ids": user_ids,
        "loaded_entries": loaded_count,
        "skipped_entries": skipped_count,
        "total_in_file": len(entries),
        "reset": reset,
    }

"""SQLite persistence for confirmed ledger entries and pending user drafts."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterator

from app.config import now_ist
from app.ledger.models import LedgerEntry, inr_to_paise, paise_to_inr

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ledger_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    entry_date TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('sale', 'expense')),
    item TEXT NOT NULL,
    quantity REAL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ledger_entries_user_date
    ON ledger_entries (user_id, entry_date);

CREATE TABLE IF NOT EXISTS pending_drafts (
    user_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('awaiting_confirmation', 'needs_clarification')),
    entries_json TEXT NOT NULL,
    pending_message TEXT,
    clarification_question TEXT,
    updated_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class DraftRecord:
    """Unconfirmed draft state stored per user_id."""

    user_id: str
    status: str
    entries: list[LedgerEntry]
    pending_message: str | None
    clarification_question: str | None
    updated_at: str


def _normalize_db_path(db_path: str | Path) -> str:
    text = str(db_path)
    if text != ":memory:":
        Path(text).parent.mkdir(parents=True, exist_ok=True)
    return text


@contextmanager
def connect(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection configured with Row factory and commit/rollback handling."""
    conn = sqlite3.connect(_normalize_db_path(db_path))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str | Path) -> None:
    """Create ledger and draft tables if they do not already exist."""
    with connect(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)


def save_entries(db_path: str | Path, user_id: str, entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
    """Insert confirmed ledger entries atomically for the given user_id."""
    if not entries:
        return []
    for entry in entries:
        if entry.user_id != user_id:
            raise ValueError(
                f"Entry user_id {entry.user_id!r} does not match target user_id {user_id!r}"
            )

    created_at = now_ist().isoformat()
    with connect(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)
        conn.executemany(
            """
            INSERT INTO ledger_entries
                (user_id, entry_date, type, item, quantity, amount_paise, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    entry.user_id,
                    entry.date.isoformat(),
                    entry.type,
                    entry.item,
                    entry.quantity,
                    inr_to_paise(entry.amount_inr),
                    created_at,
                )
                for entry in entries
            ],
        )
    return list(entries)


def list_entries_for_date(
    db_path: str | Path, user_id: str, target_date: date
) -> list[LedgerEntry]:
    """Fetch all confirmed ledger entries for one user_id and date."""
    with connect(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)
        rows = conn.execute(
            """
            SELECT user_id, entry_date, type, item, quantity, amount_paise
            FROM ledger_entries
            WHERE user_id = ? AND entry_date = ?
            ORDER BY id ASC
            """,
            (user_id, target_date.isoformat()),
        ).fetchall()

    return [
        LedgerEntry(
            user_id=row["user_id"],
            date=date.fromisoformat(row["entry_date"]),
            type=row["type"],
            item=row["item"],
            quantity=row["quantity"],
            amount_inr=paise_to_inr(row["amount_paise"]),
        )
        for row in rows
    ]


def get_draft(db_path: str | Path, user_id: str) -> DraftRecord | None:
    """Load the pending draft for user_id, if any."""
    with connect(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)
        row = conn.execute(
            """
            SELECT user_id, status, entries_json, pending_message, clarification_question, updated_at
            FROM pending_drafts
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    if row is None:
        return None

    raw_entries = json.loads(row["entries_json"])
    entries = [LedgerEntry.model_validate(item) for item in raw_entries]
    return DraftRecord(
        user_id=row["user_id"],
        status=row["status"],
        entries=entries,
        pending_message=row["pending_message"],
        clarification_question=row["clarification_question"],
        updated_at=row["updated_at"],
    )


def upsert_draft(
    db_path: str | Path,
    user_id: str,
    status: str,
    entries: Sequence[LedgerEntry],
    pending_message: str | None = None,
    clarification_question: str | None = None,
) -> DraftRecord:
    """Insert or replace the pending draft for user_id."""
    for entry in entries:
        if entry.user_id != user_id:
            raise ValueError(
                f"Draft entry user_id {entry.user_id!r} does not match {user_id!r}"
            )

    updated_at = now_ist().isoformat()
    entries_json = json.dumps([entry.model_dump(mode="json") for entry in entries])
    with connect(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)
        conn.execute(
            """
            INSERT INTO pending_drafts
                (user_id, status, entries_json, pending_message, clarification_question, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                status = excluded.status,
                entries_json = excluded.entries_json,
                pending_message = excluded.pending_message,
                clarification_question = excluded.clarification_question,
                updated_at = excluded.updated_at
            """,
            (user_id, status, entries_json, pending_message, clarification_question, updated_at),
        )

    return DraftRecord(
        user_id=user_id,
        status=status,
        entries=list(entries),
        pending_message=pending_message,
        clarification_question=clarification_question,
        updated_at=updated_at,
    )


def delete_draft(db_path: str | Path, user_id: str) -> None:
    """Delete any pending draft belonging to user_id."""
    with connect(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)
        conn.execute("DELETE FROM pending_drafts WHERE user_id = ?", (user_id,))


def commit_draft(
    db_path: str | Path, user_id: str, entries: Sequence[LedgerEntry]
) -> list[LedgerEntry]:
    """Atomically insert draft entries into ledger_entries and remove the draft for user_id."""
    for entry in entries:
        if entry.user_id != user_id:
            raise ValueError(
                f"Entry user_id {entry.user_id!r} does not match target user_id {user_id!r}"
            )

    created_at = now_ist().isoformat()
    with connect(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)
        conn.executemany(
            """
            INSERT INTO ledger_entries
                (user_id, entry_date, type, item, quantity, amount_paise, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    entry.user_id,
                    entry.date.isoformat(),
                    entry.type,
                    entry.item,
                    entry.quantity,
                    inr_to_paise(entry.amount_inr),
                    created_at,
                )
                for entry in entries
            ],
        )
        conn.execute("DELETE FROM pending_drafts WHERE user_id = ?", (user_id,))
    return list(entries)

"""SQLite-backed deduplication for incoming WhatsApp webhook message IDs."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.config import now_ist

_DEDUP_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS processed_whatsapp_messages (
    message_id TEXT PRIMARY KEY,
    processed_at TEXT NOT NULL
);
"""


def mark_message_if_new(db_path: str | Path, message_id: str) -> bool:
    """Atomically record message_id. Returns True if newly recorded, False if duplicate."""
    cleaned_id = message_id.strip()
    if not cleaned_id:
        return False

    path_text = str(db_path)
    if path_text != ":memory:":
        Path(path_text).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path_text)
    try:
        conn.executescript(_DEDUP_SCHEMA_SQL)
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO processed_whatsapp_messages (message_id, processed_at)
            VALUES (?, ?)
            """,
            (cleaned_id, now_ist().isoformat()),
        )
        conn.commit()
        return cursor.rowcount == 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

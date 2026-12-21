"""SQLite-backed user consent tracking and Hindi consent notices."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.config import now_ist

CONSENT_VERSION = "v1"
ConsentStatus = Literal["prompted", "granted", "declined", "withdrawn"]

CONSENT_PROMPT_HI = (
    "Namaste! Khata Didi aapke messages aur voice notes ko hisaab (business records), "
    "summary aur loan draft banane ke liye use karegi.\n"
    "Iske liye bahari AI services messages process karti hain; voice audio turant delete ho "
    "jaata hai aur phone number save nahi hota.\n"
    'Aap kabhi bhi "band karo" likhkar consent wapas le sakte hain.\n'
    'Shuru karne ke liye "haan" likhein (ya mana karne ke liye "nahi").'
)

CONSENT_GRANTED_HI = (
    "Dhanyavaad! Ab aap apna aaj ka hisaab text ya voice note (30 second tak) mein bhej sakte hain. "
    'Jaise: "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki."'
)

CONSENT_DECLINED_HI = (
    "Theek hai, koi baat nahi. Aapka koi business data process ya save nahi kiya gaya. "
    'Jab bhi shuru karna ho, message bhejein aur "haan" likhein.'
)

CONSENT_WITHDRAWN_HI = (
    "Aapka consent wapas le liya gaya hai aur pending draft hata diya gaya hai. "
    'Ab naye messages process nahi honge jab tak aap dobara "haan" na likhein.\n'
    "Pehle se save kiye gaye entries abhi safe hain (delete karne ke liye delete command jaldi aayega)."
)

_CONSENT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_consents (
    user_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('prompted', 'granted', 'declined', 'withdrawn')),
    consent_version TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class ConsentRecord:
    """Stored consent state for one hashed user_id."""

    user_id: str
    status: ConsentStatus
    consent_version: str
    updated_at: str


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path_text = str(db_path)
    if path_text != ":memory:":
        Path(path_text).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path_text)
    conn.row_factory = sqlite3.Row
    conn.executescript(_CONSENT_SCHEMA_SQL)
    return conn


def get_consent(db_path: str | Path, user_id: str) -> ConsentRecord | None:
    """Return the stored consent record for user_id, or None if never prompted."""
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT user_id, status, consent_version, updated_at
            FROM user_consents
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None
    return ConsentRecord(
        user_id=row["user_id"],
        status=row["status"],
        consent_version=row["consent_version"],
        updated_at=row["updated_at"],
    )


def has_consent(db_path: str | Path, user_id: str) -> bool:
    """Return True only if user_id has active granted consent."""
    record = get_consent(db_path, user_id)
    return record is not None and record.status == "granted"


def _set_consent_status(db_path: str | Path, user_id: str, status: ConsentStatus) -> ConsentRecord:
    updated_at = now_ist().isoformat()
    conn = _connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO user_consents (user_id, status, consent_version, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                status = excluded.status,
                consent_version = excluded.consent_version,
                updated_at = excluded.updated_at
            """,
            (user_id, status, CONSENT_VERSION, updated_at),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return ConsentRecord(
        user_id=user_id,
        status=status,
        consent_version=CONSENT_VERSION,
        updated_at=updated_at,
    )


def mark_consent_prompted(db_path: str | Path, user_id: str) -> ConsentRecord:
    return _set_consent_status(db_path, user_id, "prompted")


def grant_consent(db_path: str | Path, user_id: str) -> ConsentRecord:
    return _set_consent_status(db_path, user_id, "granted")


def decline_consent(db_path: str | Path, user_id: str) -> ConsentRecord:
    return _set_consent_status(db_path, user_id, "declined")


def withdraw_consent(db_path: str | Path, user_id: str) -> ConsentRecord:
    return _set_consent_status(db_path, user_id, "withdrawn")

"""Per-user data deletion across ledger, drafts, consents, and generated files (Phase 7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.ledger.db import connect
from app.passport._common import (
    DEFAULT_OUTPUT_DIR,
    resolve_db_path,
    safe_file_stem,
    validate_user_id,
)

_USER_TABLES = (
    ("ledger_entries", "deleted_ledger_entries"),
    ("pending_drafts", "deleted_drafts"),
    ("user_consents", "deleted_consents"),
)


def _existing_tables(conn) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def delete_user_data(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Delete ledger entries, drafts, consent records, and generated files for user_id.

    Coordinates cleanly with Member A's `user_consents` table when present.
    Never deletes another user's rows or files.
    See docs/interfaces.md for the full input/output/error contract.
    """
    cleaned_user_id = validate_user_id(user_id)
    target_db = resolve_db_path(db_path)

    counts = {
        "deleted_ledger_entries": 0,
        "deleted_drafts": 0,
        "deleted_consents": 0,
    }
    tables_checked: list[str] = []
    tables_not_present: list[str] = []

    if str(target_db) == ":memory:" or Path(str(target_db)).is_file():
        with connect(target_db) as conn:
            present = _existing_tables(conn)
            for table_name, count_key in _USER_TABLES:
                if table_name in present:
                    tables_checked.append(table_name)
                    cur = conn.execute(
                        f"DELETE FROM {table_name} WHERE user_id = ?",
                        (cleaned_user_id,),
                    )
                    counts[count_key] = int(cur.rowcount or 0)
                else:
                    tables_not_present.append(table_name)
    else:
        tables_not_present = [t for t, _ in _USER_TABLES]

    # Delete generated artifacts scoped strictly to this user's deterministic safe stem.
    deleted_files: list[str] = []
    out_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    if out_dir.is_dir():
        stem = safe_file_stem(cleaned_user_id)
        for pattern in (f"business_passport_{stem}.*", f"mudra_draft_{stem}.*"):
            for artifact in sorted(out_dir.glob(pattern)):
                if artifact.is_file():
                    artifact.unlink()
                    deleted_files.append(str(artifact.resolve()))

    return {
        "user_id": cleaned_user_id,
        **counts,
        "deleted_files": deleted_files,
        "tables_checked": tables_checked,
        "tables_not_present": tables_not_present,
        "note": (
            "processed_whatsapp_messages stores message_id only (no user_id column) "
            "and is not deleted per user."
        ),
    }

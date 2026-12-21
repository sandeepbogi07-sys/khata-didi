from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.extraction.consent import grant_consent
from app.ledger.db import init_db, list_entries_for_date
from app.main import app, get_db_path, get_llm_client, require_dev_endpoints_enabled


class FakeLLMClient:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_message: str) -> str:
        self.calls.append((system_prompt, user_message))
        assert self.responses, "Unexpected extra LLM call"
        return self.responses.pop(0)


def _make_client(tmp_path: Path, llm_responses: list[str]) -> tuple[TestClient, Path, FakeLLMClient]:
    db_path = tmp_path / "api_test.db"
    init_db(db_path)
    for uid in ("didi-1", "didi-2", "didi-ist"):
        grant_consent(db_path, uid)
    fake_llm = FakeLLMClient(llm_responses)

    app.dependency_overrides[get_db_path] = lambda: db_path
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    app.dependency_overrides[require_dev_endpoints_enabled] = lambda: None
    return TestClient(app), db_path, fake_llm


@pytest.fixture(autouse=True)
def _clear_overrides() -> None:
    yield
    app.dependency_overrides.clear()


def test_full_conversation_with_correction_and_haan_confirmation(tmp_path: Path) -> None:
    target = date(2026, 12, 21)
    initial_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                },
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                },
            ],
            "clarification_question": None,
        }
    )
    corrected_json = json.dumps(
        {
            "action": "update",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                },
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 350,
                },
            ],
            "clarification_question": None,
        }
    )
    client, db_path, _ = _make_client(tmp_path, [initial_json, corrected_json])

    r1 = client.post(
        "/message",
        json={
            "user_id": "didi-1",
            "message": "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki.",
            "date": target.isoformat(),
        },
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["status"] == "awaiting_confirmation"
    assert body1["saved"] is False
    assert len(body1["pending_entries"]) == 2
    assert type(body1["pending_entries"][0]["amount_inr"]) is int
    assert body1["pending_entries"][0]["amount_inr"] == 800
    assert body1["pending_entries"][0]["quantity"] == 12
    assert body1["pending_entries"][1]["amount_inr"] == 300
    assert list_entries_for_date(db_path, "didi-1", target) == []

    # Correction before saving — still must NOT write to SQLite.
    r2 = client.post(
        "/message",
        json={
            "user_id": "didi-1",
            "message": "sabzi 350 ki thi",
            "date": target.isoformat(),
        },
    )
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["status"] == "awaiting_confirmation"
    assert body2["saved"] is False
    assert body2["pending_entries"][1]["amount_inr"] == 350
    assert list_entries_for_date(db_path, "didi-1", target) == []

    # Confirm with "haan" — now saves and returns Python-calculated totals as JSON numbers.
    r3 = client.post(
        "/message",
        json={"user_id": "didi-1", "message": "haan", "date": target.isoformat()},
    )
    assert r3.status_code == 200
    body3 = r3.json()
    assert body3["status"] == "saved"
    assert body3["saved"] is True
    assert len(body3["saved_entries"]) == 2
    assert type(body3["daily_totals"]["total_sales_inr"]) is int
    assert body3["daily_totals"]["total_sales_inr"] == 800
    assert body3["daily_totals"]["total_expenses_inr"] == 350
    assert body3["daily_totals"]["net_inr"] == 450

    stored = list_entries_for_date(db_path, "didi-1", target)
    assert len(stored) == 2

    totals_resp = client.get(f"/totals?user_id=didi-1&date={target.isoformat()}")
    assert totals_resp.status_code == 200
    totals = totals_resp.json()
    assert totals["user_id"] == "didi-1"
    assert totals["total_sales_inr"] == 800
    assert totals["total_expenses_inr"] == 350
    assert totals["net_inr"] == 450


def test_new_entry_added_to_pending_draft_without_dropping_existing(tmp_path: Path) -> None:
    target = date(2026, 12, 21)
    first_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                },
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                },
            ],
        }
    )
    # Mock LLM returning action="add" with ONLY the newly mentioned entry.
    new_entry_only = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "doodh",
                    "quantity": None,
                    "amount_inr": 60.5,
                }
            ],
        }
    )
    # Mock LLM returning action="add" with all existing entries plus the new one.
    all_entries_included = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                },
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                },
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "doodh",
                    "quantity": None,
                    "amount_inr": 60.5,
                },
                {
                    "date": target.isoformat(),
                    "type": "sale",
                    "item": "chai",
                    "quantity": 4,
                    "amount_inr": 40,
                },
            ],
        }
    )
    client, db_path, _ = _make_client(tmp_path, [first_json, new_entry_only, all_entries_included])

    r1 = client.post(
        "/message",
        json={
            "user_id": "didi-1",
            "message": "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki.",
            "date": target.isoformat(),
        },
    )
    assert len(r1.json()["pending_entries"]) == 2

    # Appends doodh without dropping tiffin or sabzi.
    r2 = client.post(
        "/message",
        json={
            "user_id": "didi-1",
            "message": "doodh 60.50 ka liya",
            "date": target.isoformat(),
        },
    )
    assert r2.status_code == 200
    items_after_r2 = [e["item"] for e in r2.json()["pending_entries"]]
    assert items_after_r2 == ["tiffin", "sabzi", "doodh"]
    assert type(r2.json()["pending_entries"][2]["amount_inr"]) is float
    assert r2.json()["pending_entries"][2]["amount_inr"] == 60.5

    # Full list response from LLM does not double-append existing items.
    r3 = client.post(
        "/message",
        json={
            "user_id": "didi-1",
            "message": "4 chai 40 aaye",
            "date": target.isoformat(),
        },
    )
    items_after_r3 = [e["item"] for e in r3.json()["pending_entries"]]
    assert items_after_r3 == ["tiffin", "sabzi", "doodh", "chai"]
    assert list_entries_for_date(db_path, "didi-1", target) == []

    r4 = client.post(
        "/message",
        json={"user_id": "didi-1", "message": "haan", "date": target.isoformat()},
    )
    assert r4.status_code == 200
    totals = r4.json()["daily_totals"]
    assert totals["total_sales_inr"] == 840
    assert totals["total_expenses_inr"] == 360.5
    assert totals["net_inr"] == 479.5
    assert totals["entry_count"] == 4


def test_drafts_and_totals_are_isolated_by_user_id(tmp_path: Path) -> None:
    target = date(2026, 12, 21)
    didi1_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 10,
                    "amount_inr": 700,
                }
            ],
        }
    )
    didi2_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "kapda",
                    "quantity": None,
                    "amount_inr": 400,
                }
            ],
        }
    )
    client, db_path, _ = _make_client(tmp_path, [didi1_json, didi2_json])

    client.post(
        "/message",
        json={"user_id": "didi-1", "message": "10 tiffin 700", "date": target.isoformat()},
    )
    client.post(
        "/message",
        json={"user_id": "didi-2", "message": "kapda 400", "date": target.isoformat()},
    )

    # Confirming didi-1 must NOT save or clear didi-2's draft.
    r_save_1 = client.post(
        "/message",
        json={"user_id": "didi-1", "message": "haan", "date": target.isoformat()},
    )
    assert r_save_1.json()["saved"] is True
    assert len(list_entries_for_date(db_path, "didi-1", target)) == 1
    assert len(list_entries_for_date(db_path, "didi-2", target)) == 0

    totals_1 = client.get(f"/totals?user_id=didi-1&date={target.isoformat()}").json()
    totals_2 = client.get(f"/totals?user_id=didi-2&date={target.isoformat()}").json()
    assert totals_1["total_sales_inr"] == 700
    assert totals_1["entry_count"] == 1
    assert totals_2["total_sales_inr"] == 0
    assert totals_2["total_expenses_inr"] == 0
    assert totals_2["entry_count"] == 0

    # didi-2's draft is still awaiting confirmation and saves independently.
    r_save_2 = client.post(
        "/message",
        json={"user_id": "didi-2", "message": "haan", "date": target.isoformat()},
    )
    assert r_save_2.json()["saved"] is True
    assert r_save_2.json()["daily_totals"]["total_expenses_inr"] == 400


def test_unclear_addition_preserves_existing_draft_entries(tmp_path: Path) -> None:
    target = date(2026, 12, 21)
    first_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                }
            ],
        }
    )
    unclear_add = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "doodh",
                    "quantity": None,
                    "amount_inr": None,
                }
            ],
        }
    )
    resolved_add = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "expense",
                    "item": "doodh",
                    "quantity": None,
                    "amount_inr": 60,
                }
            ],
        }
    )
    client, db_path, _ = _make_client(tmp_path, [first_json, unclear_add, resolved_add])

    client.post(
        "/message",
        json={"user_id": "didi-1", "message": "12 tiffin 800", "date": target.isoformat()},
    )
    r_clarify = client.post(
        "/message",
        json={"user_id": "didi-1", "message": "doodh liya", "date": target.isoformat()},
    )
    assert r_clarify.json()["status"] == "needs_clarification"
    assert [e["item"] for e in r_clarify.json()["pending_entries"]] == ["tiffin"]

    # Replying "haan" while clarification is pending must NOT save.
    r_premature = client.post(
        "/message",
        json={"user_id": "didi-1", "message": "haan", "date": target.isoformat()},
    )
    assert r_premature.json()["saved"] is False
    assert r_premature.json()["status"] == "needs_clarification"
    assert list_entries_for_date(db_path, "didi-1", target) == []

    # Resolving the amount keeps tiffin and appends doodh.
    r_resolved = client.post(
        "/message",
        json={"user_id": "didi-1", "message": "60 rupaye", "date": target.isoformat()},
    )
    assert r_resolved.json()["status"] == "awaiting_confirmation"
    assert [e["item"] for e in r_resolved.json()["pending_entries"]] == ["tiffin", "doodh"]


def test_post_message_and_totals_default_date_to_ist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2026-12-21 20:00 UTC == 2026-12-22 01:30 IST.
    fake_ist = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc).astimezone(config.IST)
    monkeypatch.setattr(config, "now_ist", lambda: fake_ist)

    llm_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {"date": None, "type": "sale", "item": "chai", "quantity": 5, "amount_inr": 50}
            ],
        }
    )
    client, _, _ = _make_client(tmp_path, [llm_json])

    r1 = client.post("/message", json={"user_id": "didi-ist", "message": "5 chai 50 aaye"})
    assert r1.status_code == 200
    assert r1.json()["pending_entries"][0]["date"] == "2026-12-22"

    r2 = client.post("/message", json={"user_id": "didi-ist", "message": "haan"})
    assert r2.status_code == 200
    assert r2.json()["daily_totals"]["date"] == "2026-12-22"

    r3 = client.get("/totals?user_id=didi-ist")
    assert r3.status_code == 200
    assert r3.json()["date"] == "2026-12-22"
    assert r3.json()["total_sales_inr"] == 50


def test_cancel_discards_draft_without_saving(tmp_path: Path) -> None:
    target = date(2026, 12, 21)
    llm_json = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": target.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 1,
                    "amount_inr": 80,
                }
            ],
        }
    )
    client, db_path, _ = _make_client(tmp_path, [llm_json])

    client.post(
        "/message",
        json={"user_id": "didi-1", "message": "1 tiffin 80", "date": target.isoformat()},
    )
    r_cancel = client.post(
        "/message",
        json={"user_id": "didi-1", "message": "nahi", "date": target.isoformat()},
    )
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "cancelled"
    assert r_cancel.json()["saved"] is False
    assert list_entries_for_date(db_path, "didi-1", target) == []

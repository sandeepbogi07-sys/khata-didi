from __future__ import annotations

import importlib.util
import json
import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.extraction.consent import grant_consent
from app.extraction.conversation import handle_message
from app.extraction.extractor import extract_entries
from app.ledger.db import get_draft, init_db, list_entries_for_date


class FakeLLMClient:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_message: str) -> str:
        self.calls.append((system_prompt, user_message))
        assert self.responses, "FakeLLMClient ran out of responses"
        return self.responses.pop(0)


def test_multiple_items_in_one_message() -> None:
    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                    "payment_status": "settled",
                },
                {
                    "date": "2026-12-21",
                    "type": "sale",
                    "item": "chai",
                    "quantity": 5,
                    "amount_inr": 50,
                    "payment_status": "settled",
                },
                {
                    "date": "2026-12-21",
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                    "payment_status": "settled",
                },
                {
                    "date": "2026-12-21",
                    "type": "expense",
                    "item": "doodh",
                    "quantity": 2,
                    "amount_inr": 120,
                    "payment_status": "settled",
                },
            ],
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries(
        "Aaj 12 tiffin bike 800 aaye, 5 chai 50 ki, sabzi 300 aur 2 litre doodh 120 ka.",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "ready"
    assert [e.item for e in result.entries] == ["tiffin", "chai", "sabzi", "doodh"]
    assert [e.type for e in result.entries] == ["sale", "sale", "expense", "expense"]
    assert [e.amount_inr for e in result.entries] == [
        Decimal("800.00"),
        Decimal("50.00"),
        Decimal("300.00"),
        Decimal("120.00"),
    ]


def test_hindi_number_words_hinglish_and_devanagari() -> None:
    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                    "payment_status": "settled",
                },
                {
                    "date": "2026-12-21",
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 150,
                    "payment_status": "settled",
                },
                {
                    "date": "2026-12-21",
                    "type": "expense",
                    "item": "chini",
                    "quantity": 2,
                    "amount_inr": 100,
                    "payment_status": "settled",
                },
            ],
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries(
        "Baarah tiffin aath sau ke bike, dedh sau ki sabzi, दो किलो चीनी सौ रुपये।",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "ready"
    assert result.entries[0].quantity == 12
    assert result.entries[0].amount_inr == Decimal("800.00")
    assert result.entries[1].amount_inr == Decimal("150.00")
    assert result.entries[2].quantity == 2
    assert result.entries[2].amount_inr == Decimal("100.00")
    # Ensure prompt instructs LLM about Hindi number words.
    assert "baarah" in fake.calls[0][0].lower()
    assert "dedh sau" in fake.calls[0][0].lower()


def test_kal_resolves_to_previous_day_including_month_boundary() -> None:
    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "kal",
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 10,
                    "amount_inr": 700,
                    "payment_status": "settled",
                },
                {
                    "date": "aaj",
                    "type": "expense",
                    "item": "gas",
                    "quantity": None,
                    "amount_inr": 250,
                    "payment_status": "settled",
                },
            ],
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries(
        "Kal 10 tiffin 700 ke bike, aaj gas 250.",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 1),
    )

    assert result.status == "ready"
    assert result.entries[0].date == date(2026, 11, 30)
    assert result.entries[1].date == date(2026, 12, 1)


@pytest.mark.parametrize(
    "sentence",
    [
        "10 tiffin 700 ke bike, baaki 2 tiffin bache hain.",
        "500 ke baki saman bech diye aaj.",
        "12 में से 10 टिफिन 800 के बिके, बाकी 2 बचे।",
    ],
)
def test_baaki_meaning_remaining_does_not_trigger_udhaar(sentence: str) -> None:
    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 10,
                    "amount_inr": 700,
                    "payment_status": "settled",
                }
            ],
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries(
        sentence,
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "ready"
    assert result.dropped_unpaid is False
    assert result.notices == []
    assert len(result.entries) == 1


def test_udhaar_backup_triggers_when_llm_returns_settled() -> None:
    # LLM mistakenly returns settled even though message mentions "udhaar".
    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 5,
                    "amount_inr": 500,
                    "payment_status": "settled",
                }
            ],
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries(
        "Ramesh ko 5 tiffin 500 ke udhaar diye.",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "needs_clarification"
    assert result.entries == []
    assert result.question is not None
    assert "paise" in result.question.lower()


def test_unpaid_udhaar_sale_not_saved_and_explains_in_hindi(tmp_path: Path) -> None:
    db_path = tmp_path / "udhaar_sale.db"
    init_db(db_path)
    grant_consent(db_path, "didi-1")
    day = date(2026, 12, 21)

    unpaid_payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": day.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 5,
                    "amount_inr": 500,
                    "payment_status": "unpaid",
                }
            ],
        }
    )
    fake = FakeLLMClient([unpaid_payload])

    resp = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="Ramesh ko 500 ka tiffin udhaar diya, abhi paise nahi mile.",
        reference_date=day,
    )

    assert resp.saved is False
    assert resp.status == "cancelled"
    assert resp.pending_entries == []
    assert "udhaar" in resp.reply.lower()
    assert "supported nahi" in resp.reply.lower()
    assert get_draft(db_path, "didi-1") is None
    assert list_entries_for_date(db_path, "didi-1", day) == []


def test_unpaid_purchase_dropped_while_keeping_other_entries_in_draft(tmp_path: Path) -> None:
    db_path = tmp_path / "mixed_udhaar.db"
    init_db(db_path)
    grant_consent(db_path, "didi-1")
    day = date(2026, 12, 21)

    mixed_payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": day.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                    "payment_status": "settled",
                },
                {
                    "date": day.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                    "payment_status": "unpaid",
                },
            ],
        }
    )
    fake = FakeLLMClient([mixed_payload])

    r1 = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="Aaj 12 tiffin bike 800 aaye, aur 300 ki sabzi udhaar li, paise nahi diye.",
        reference_date=day,
    )

    assert r1.status == "awaiting_confirmation"
    assert r1.saved is False
    assert len(r1.pending_entries) == 1
    assert r1.pending_entries[0].item == "tiffin"
    assert r1.pending_entries[0].amount_inr == Decimal("800.00")
    assert "sabzi" in r1.reply.lower()
    assert "udhaar" in r1.reply.lower()
    assert "supported nahi" in r1.reply.lower()

    r2 = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="haan",
        reference_date=day,
    )
    assert r2.saved is True
    assert len(r2.saved_entries) == 1
    assert r2.daily_totals is not None
    assert r2.daily_totals.total_sales_inr == Decimal("800.00")
    assert r2.daily_totals.total_expenses_inr == Decimal("0.00")


def test_partial_payment_records_only_explicitly_stated_received_amount(tmp_path: Path) -> None:
    db_path = tmp_path / "partial.db"
    init_db(db_path)
    grant_consent(db_path, "didi-1")
    day = date(2026, 12, 21)

    partial_stated = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": day.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": None,
                    "amount_inr": 500,
                    "payment_status": "partial",
                    "received_or_paid_amount_inr": 200,
                }
            ],
        }
    )
    fake = FakeLLMClient([partial_stated])

    r1 = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="Ramesh ko 500 ka tiffin diya, 200 mil gaye, baaki udhaar.",
        reference_date=day,
    )

    assert r1.status == "awaiting_confirmation"
    assert r1.saved is False
    assert len(r1.pending_entries) == 1
    assert r1.pending_entries[0].amount_inr == Decimal("200.00")
    assert "200" in r1.reply
    assert "udhaar" in r1.reply.lower()

    r2 = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="haan",
        reference_date=day,
    )
    assert r2.saved is True
    assert r2.daily_totals is not None
    assert r2.daily_totals.total_sales_inr == Decimal("200.00")


def test_partial_payment_without_stated_received_amount_asks_instead_of_calculating() -> None:
    partial_missing = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": None,
                    "amount_inr": 800,
                    "payment_status": "settled",
                },
                {
                    "date": "2026-12-21",
                    "type": "sale",
                    "item": "saree",
                    "quantity": None,
                    "amount_inr": 500,
                    "payment_status": "partial",
                    "received_or_paid_amount_inr": None,
                },
            ],
        }
    )
    fake = FakeLLMClient([partial_missing])

    result = extract_entries(
        "Aaj tiffin 800 ke bike, aur 500 ki saree mein 300 udhaar hai.",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "needs_clarification"
    # Existing valid entry in the same message MUST be kept.
    assert [e.item for e in result.entries] == ["tiffin"]
    assert result.question is not None
    assert "saree" in result.question.lower()
    assert "kitne rupaye" in result.question.lower()


def test_clarification_on_one_item_never_drops_other_items(tmp_path: Path) -> None:
    db_path = tmp_path / "clarify_keep.db"
    init_db(db_path)
    grant_consent(db_path, "didi-1")
    day = date(2026, 12, 21)

    first_turn = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": day.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                    "payment_status": "settled",
                },
                {
                    "date": day.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": None,
                    "payment_status": "settled",
                },
            ],
        }
    )
    second_turn = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": day.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                    "payment_status": "settled",
                }
            ],
        }
    )
    fake = FakeLLMClient([first_turn, second_turn])

    r1 = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="Aaj 12 tiffin bike 800 aaye, aur sabzi li.",
        reference_date=day,
    )
    assert r1.status == "needs_clarification"
    assert [e.item for e in r1.pending_entries] == ["tiffin"]

    r2 = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="300 ki",
        reference_date=day,
    )
    assert r2.status == "awaiting_confirmation"
    assert [e.item for e in r2.pending_entries] == ["tiffin", "sabzi"]
    assert list_entries_for_date(db_path, "didi-1", day) == []

    r3 = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="haan",
        reference_date=day,
    )
    assert r3.saved is True
    assert len(r3.saved_entries) == 2
    assert r3.daily_totals is not None
    assert r3.daily_totals.total_sales_inr == Decimal("800.00")
    assert r3.daily_totals.total_expenses_inr == Decimal("300.00")


def test_correction_and_hindi_cancellation_preserve_safety(tmp_path: Path) -> None:
    db_path = tmp_path / "correct_cancel.db"
    init_db(db_path)
    grant_consent(db_path, "didi-1")
    day = date(2026, 12, 21)

    initial = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": day.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 12,
                    "amount_inr": 800,
                    "payment_status": "settled",
                },
                {
                    "date": day.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                    "payment_status": "settled",
                },
            ],
        }
    )
    corrected = json.dumps(
        {
            "action": "update",
            "entries": [
                {
                    "date": day.isoformat(),
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 10,
                    "amount_inr": 750,
                    "payment_status": "settled",
                },
                {
                    "date": day.isoformat(),
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                    "payment_status": "settled",
                },
            ],
        }
    )
    fake = FakeLLMClient([initial, corrected])

    handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="Aaj 12 tiffin bike 800 aaye, sabzi 300 ki.",
        reference_date=day,
    )
    r_corr = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="12 nahi 10 tiffin 750 ke the",
        reference_date=day,
    )
    assert r_corr.status == "awaiting_confirmation"
    assert r_corr.pending_entries[0].quantity == 10
    assert r_corr.pending_entries[0].amount_inr == Decimal("750.00")
    assert r_corr.pending_entries[1].item == "sabzi"
    assert r_corr.pending_entries[1].amount_inr == Decimal("300.00")

    r_cancel = handle_message(
        db_path=db_path,
        llm_client=fake,
        user_id="didi-1",
        message="नहीं",
        reference_date=day,
    )
    assert r_cancel.status == "cancelled"
    assert r_cancel.saved is False
    assert get_draft(db_path, "didi-1") is None
    assert list_entries_for_date(db_path, "didi-1", day) == []


def test_no_message_text_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "no_log.db"
    init_db(db_path)
    grant_consent(db_path, "didi-1")
    secret_phrase = "SECRET_UNIQUE_MESSAGE_9876543210"
    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "sale",
                    "item": "tiffin",
                    "quantity": 1,
                    "amount_inr": 80,
                    "payment_status": "settled",
                }
            ],
        }
    )
    fake = FakeLLMClient([payload])

    with caplog.at_level(logging.DEBUG):
        handle_message(
            db_path=db_path,
            llm_client=fake,
            user_id="didi-1",
            message=secret_phrase,
            reference_date=date(2026, 12, 21),
        )

    assert secret_phrase not in caplog.text


def test_try_live_script_exits_cleanly_without_env_config(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "try_live.py"
    spec = importlib.util.spec_from_file_location("try_live", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    monkeypatch.setenv("LLM_BASE_URL", "")
    monkeypatch.setenv("LLM_MODEL", "")
    monkeypatch.setenv("LLM_API_KEY", "")

    exit_code = module.main(["try_live.py"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Configuration error" in captured.err

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app import config
from app.extraction.extractor import extract_entries
from app.extraction.llm_client import (
    LLMConfigurationError,
    OpenAICompatibleLLMClient,
    create_llm_client_from_settings,
)
from app.ledger.models import LedgerEntry


class FakeLLMClient:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system_prompt: str, user_message: str) -> str:
        self.calls.append((system_prompt, user_message))
        assert self.responses, "FakeLLMClient ran out of configured responses"
        return self.responses.pop(0)


def test_extract_tiffin_and_sabzi_example() -> None:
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
                },
                {
                    "date": "2026-12-21",
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 300,
                },
            ],
            "clarification_question": None,
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries(
        "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki.",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "ready"
    assert len(result.entries) == 2

    sale, expense = result.entries
    assert sale.user_id == "didi-1"
    assert sale.date == date(2026, 12, 21)
    assert sale.type == "sale"
    assert sale.item == "tiffin"
    assert sale.quantity == 12
    assert sale.amount_inr == Decimal("800.00")

    assert expense.user_id == "didi-1"
    assert expense.date == date(2026, 12, 21)
    assert expense.type == "expense"
    assert expense.item == "sabzi"
    assert expense.quantity is None
    assert expense.amount_inr == Decimal("300.00")


def test_extract_unclear_amount_asks_question_instead_of_guessing() -> None:
    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": None,
                }
            ],
            "clarification_question": None,
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries(
        "Aaj sabzi li.",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "needs_clarification"
    assert result.entries == []
    assert result.question is not None
    assert "sabzi" in result.question.lower()


def test_extract_unclear_type_asks_question_instead_of_guessing() -> None:
    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": None,
                    "item": "maal",
                    "quantity": None,
                    "amount_inr": 500,
                }
            ],
            "clarification_question": None,
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries(
        "Aaj 500 ka maal.",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "needs_clarification"
    assert result.entries == []
    assert result.question is not None
    assert "sale" in result.question.lower()
    assert "expense" in result.question.lower()


def test_extract_handles_markdown_fenced_json() -> None:
    fenced = """```json
    {
      "action": "add",
      "entries": [
        {"date": "2026-12-21", "type": "sale", "item": "chai", "quantity": 5, "amount_inr": 50}
      ],
      "clarification_question": null
    }
    ```"""
    fake = FakeLLMClient([fenced])

    result = extract_entries(
        "5 chai 50 aaye",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
    )

    assert result.status == "ready"
    assert len(result.entries) == 1
    assert result.entries[0].amount_inr == Decimal("50.00")


def test_extract_rejects_invalid_json_and_negative_amount() -> None:
    fake_bad_json = FakeLLMClient(["not valid json at all"])
    res_bad = extract_entries("kuch bhi", user_id="didi-1", llm_client=fake_bad_json)
    assert res_bad.status == "needs_clarification"
    assert res_bad.entries == []

    negative_payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": -100,
                }
            ],
        }
    )
    fake_neg = FakeLLMClient([negative_payload])
    res_neg = extract_entries(
        "sabzi -100",
        user_id="didi-1",
        llm_client=fake_neg,
        reference_date=date(2026, 12, 21),
    )
    assert res_neg.status == "needs_clarification"
    assert res_neg.entries == []


def test_extract_defaults_date_to_ist_when_omitted(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2026-12-21 20:00 UTC is 2026-12-22 01:30 IST (next calendar day in India).
    fake_ist = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc).astimezone(config.IST)
    monkeypatch.setattr(config, "now_ist", lambda: fake_ist)
    assert config.today_ist() == date(2026, 12, 22)

    payload = json.dumps(
        {
            "action": "add",
            "entries": [
                {"date": None, "type": "sale", "item": "tiffin", "quantity": 2, "amount_inr": 160}
            ],
        }
    )
    fake = FakeLLMClient([payload])

    result = extract_entries("2 tiffin 160 aaye", user_id="didi-1", llm_client=fake)
    assert result.status == "ready"
    assert result.entries[0].date == date(2026, 12, 22)
    sent_payload = json.loads(fake.calls[0][1])
    assert sent_payload["reference_date"] == "2026-12-22"


def test_extract_update_refuses_to_silently_drop_existing_entries() -> None:
    existing = [
        LedgerEntry(
            user_id="didi-1",
            date=date(2026, 12, 21),
            type="sale",
            item="tiffin",
            quantity=12,
            amount_inr=800,
        ),
        LedgerEntry(
            user_id="didi-1",
            date=date(2026, 12, 21),
            type="expense",
            item="sabzi",
            quantity=None,
            amount_inr=300,
        ),
    ]
    # Simulate an LLM mistakenly dropping existing entries during an update.
    bad_update = json.dumps(
        {
            "action": "update",
            "entries": [
                {
                    "date": "2026-12-21",
                    "type": "expense",
                    "item": "sabzi",
                    "quantity": None,
                    "amount_inr": 350,
                }
            ],
        }
    )
    fake = FakeLLMClient([bad_update])
    result = extract_entries(
        "sabzi 350 ki thi",
        user_id="didi-1",
        llm_client=fake,
        reference_date=date(2026, 12, 21),
        existing_entries=existing,
    )

    assert result.status == "needs_clarification"
    assert result.entries == existing


def test_openai_compatible_client_requires_all_three_env_vars() -> None:
    with pytest.raises(LLMConfigurationError, match="LLM_BASE_URL"):
        create_llm_client_from_settings(
            config.Settings(
                database_url="sqlite:///:memory:",
                llm_base_url=None,
                llm_model="gemini-2.5-flash",
                llm_api_key="real-key",
            )
        )
    with pytest.raises(LLMConfigurationError, match="LLM_MODEL"):
        create_llm_client_from_settings(
            config.Settings(
                database_url="sqlite:///:memory:",
                llm_base_url="https://example.com/v1/",
                llm_model="",
                llm_api_key="real-key",
            )
        )
    with pytest.raises(LLMConfigurationError, match="LLM_API_KEY"):
        create_llm_client_from_settings(
            config.Settings(
                database_url="sqlite:///:memory:",
                llm_base_url="https://example.com/v1/",
                llm_model="gemini-2.5-flash",
                llm_api_key="replace-with-llm-api-key",
            )
        )


def test_openai_compatible_client_calls_chat_completions_via_httpx() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"action": "add", "entries": []}'}}]},
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http_client:
        client = OpenAICompatibleLLMClient(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            model="gemini-2.5-flash",
            api_key="test-secret-key",
            http_client=http_client,
        )
        content = client.complete_json("sys", "usr")

    assert content == '{"action": "add", "entries": []}'
    assert (
        captured["url"]
        == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert captured["auth"] == "Bearer test-secret-key"
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["model"] == "gemini-2.5-flash"
    assert body["response_format"] == {"type": "json_object"}


def test_openai_compatible_client_retries_on_503(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0
    monkeypatch.setattr("app.extraction.llm_client.time.sleep", lambda _s: None)

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"error": "temporary unavailable"})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"action": "add", "entries": []}'}}]},
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http_client:
        client = OpenAICompatibleLLMClient(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            model="gemini-3.5-flash-lite",
            api_key="test-secret-key",
            http_client=http_client,
        )
        content = client.complete_json("sys", "usr")

    assert attempts == 2
    assert content == '{"action": "add", "entries": []}'


def test_load_dotenv_reads_file_without_overriding_existing_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        'LLM_BASE_URL="https://example.test/v1/"\n'
        "LLM_MODEL=test-model\n"
        "LLM_API_KEY=from-dotenv\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "already-set")

    config.load_dotenv(env_file)

    assert config.os.environ["LLM_BASE_URL"] == "https://example.test/v1/"
    assert config.os.environ["LLM_MODEL"] == "test-model"
    assert config.os.environ["LLM_API_KEY"] == "already-set"

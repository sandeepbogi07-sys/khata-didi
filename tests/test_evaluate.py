from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from app.extraction.llm_client import LLMRequestError
from app.speech.transcriber import REPEAT_AUDIO_MESSAGE_HI, TranscriptionResult

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "evaluate.py"
_SPEC = importlib.util.spec_from_file_location("evaluate_script", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
evaluate = importlib.util.module_from_spec(_SPEC)
import sys

sys.modules["evaluate_script"] = evaluate
_SPEC.loader.exec_module(evaluate)


class MappingSTT:
    def __init__(self, results_by_bytes: dict[bytes, list[TranscriptionResult]]) -> None:
        self.results_by_bytes = {k: list(v) for k, v in results_by_bytes.items()}
        self.calls: list[bytes] = []

    def transcribe_file(
        self, audio_path: Path, *, mime_type: str | None = None
    ) -> TranscriptionResult:
        data = audio_path.read_bytes()
        self.calls.append(data)
        queue = self.results_by_bytes[data]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def transcribe_bytes(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "audio.ogg",
        mime_type: str | None = None,
    ) -> TranscriptionResult:
        raise AssertionError("not used")


class SequenceLLM:
    def __init__(self, items: list[str | Exception]) -> None:
        self.items = list(items)
        self.calls = 0

    def complete_json(self, system_prompt: str, user_message: str) -> str:
        self.calls += 1
        nxt = self.items.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _write_csv(path: Path, rows: list[str]) -> Path:
    header = "clip_filename,reference_date,type,item,quantity,amount_inr,expected_status"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


def test_evaluate_reports_exact_item_qty_and_completely_correct_clips(tmp_path: Path) -> None:
    clips_dir = tmp_path / "audio" / "eval"
    clips_dir.mkdir(parents=True)
    clip1 = clips_dir / "c1.ogg"
    clip2 = clips_dir / "c2.ogg"
    clip1.write_bytes(b"CLIP1")
    clip2.write_bytes(b"CLIP2")

    csv_path = _write_csv(
        clips_dir / "expected.csv",
        [
            "c1.ogg,2026-12-21,sale,tiffin,12,800,awaiting_confirmation",
            "c1.ogg,2026-12-21,expense,sabzi,,300,awaiting_confirmation",
            "c2.ogg,2026-12-21,sale,chai,5,50,awaiting_confirmation",
        ],
    )
    expectations = evaluate.load_expectations(csv_path)
    stt = MappingSTT(
        {
            b"CLIP1": [TranscriptionResult(ok=True, transcript="tiffin sabzi", language_code="hi-IN")],
            b"CLIP2": [TranscriptionResult(ok=True, transcript="chai", language_code="hi-IN")],
        }
    )
    llm = SequenceLLM(
        [
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {"date": "2026-12-21", "type": "sale", "item": "tiffin", "quantity": 12, "amount_inr": 800},
                        {"date": "2026-12-21", "type": "expense", "item": "sabzi", "quantity": None, "amount_inr": 300},
                    ],
                }
            ),
            # Wrong item name & wrong quantity on c2, though type+amount are right.
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {"date": "2026-12-21", "type": "sale", "item": "tea", "quantity": 4, "amount_inr": 50},
                    ],
                }
            ),
        ]
    )

    report = evaluate.evaluate_clips(
        expectations=expectations,
        clips_dir=clips_dir,
        stt_provider=stt,
        llm_client=llm,
        stt_model="saaras:v4",
        stt_mode="codemix",
        stt_language_code="hi-IN",
        llm_model="gemini-3.5-flash-lite",
    )

    s = report["summary"]
    assert s["total_clips"] == 2
    assert s["completely_correct_clips"] == 2
    assert s["correct_type_and_amount"] == 3
    assert s["total_expected_entries"] == 3
    assert s["correct_item"] == 2
    assert s["expected_quantity_entries"] == 2
    assert s["correct_quantity"] == 1
    assert s["missed_entries"] == 0
    assert s["extra_entries"] == 0

    meta = report["metadata"]
    assert meta["stt_model"] == "saaras:v4"
    assert meta["stt_mode"] == "codemix"
    assert meta["llm_model"] == "gemini-3.5-flash-lite"
    assert date.fromisoformat(meta["date"])

    text = evaluate.format_report_text(report)
    assert "2/2 (100.0%)" in text
    assert "3/3 (100.0%)" in text
    assert "2/3 (66.7%)" in text
    assert "1/2 (50.0%)" in text
    # Original clips must never be deleted.
    assert clip1.exists() and clip2.exists()


def test_evaluate_missed_extra_wrong_type_and_missing_clip_count_as_failures(
    tmp_path: Path,
) -> None:
    clips_dir = tmp_path / "audio" / "eval"
    clips_dir.mkdir(parents=True)
    (clips_dir / "c_wrong.ogg").write_bytes(b"WRONG")

    csv_path = _write_csv(
        clips_dir / "expected.csv",
        [
            "c_wrong.ogg,2026-12-21,sale,tiffin,12,800,awaiting_confirmation",
            "c_wrong.ogg,2026-12-21,expense,sabzi,,300,awaiting_confirmation",
            "c_missing.ogg,2026-12-21,sale,chai,2,20,awaiting_confirmation",
        ],
    )
    expectations = evaluate.load_expectations(csv_path)
    stt = MappingSTT(
        {b"WRONG": [TranscriptionResult(ok=True, transcript="wrong", language_code="hi-IN")]}
    )
    # Wrong type on 800 (expense instead of sale), and missed sabzi 300.
    llm = SequenceLLM(
        [
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {"date": "2026-12-21", "type": "expense", "item": "tiffin", "quantity": 12, "amount_inr": 800}
                    ],
                }
            )
        ]
    )

    report = evaluate.evaluate_clips(
        expectations=expectations,
        clips_dir=clips_dir,
        stt_provider=stt,
        llm_client=llm,
        stt_model="saaras:v4",
        stt_mode="transcribe",
        stt_language_code="hi-IN",
        llm_model="gemini-3.5-flash-lite",
    )

    s = report["summary"]
    assert s["total_clips"] == 2
    assert s["completely_correct_clips"] == 0
    assert s["missing_clips"] == 1
    assert s["wrong_extraction_clips"] == 1
    assert s["total_expected_entries"] == 3
    assert s["correct_type_and_amount"] == 0
    assert s["missed_entries"] == 3
    assert s["extra_entries"] == 1
    assert len(report["wrong_extractions"]) == 1
    assert len(report["other_failures"]) == 1


def test_evaluate_non_entry_cases_reported_separately_and_count_extra_entries(
    tmp_path: Path,
) -> None:
    clips_dir = tmp_path / "audio" / "eval"
    clips_dir.mkdir(parents=True)
    (clips_dir / "clarify_ok.ogg").write_bytes(b"CL_OK")
    (clips_dir / "udhaar_bad.ogg").write_bytes(b"UD_BAD")

    csv_path = _write_csv(
        clips_dir / "expected.csv",
        [
            "clarify_ok.ogg,2026-12-21,,,,,needs_clarification",
            "udhaar_bad.ogg,2026-12-21,,,,,cancelled",
        ],
    )
    expectations = evaluate.load_expectations(csv_path)
    stt = MappingSTT(
        {
            b"CL_OK": [TranscriptionResult(ok=True, transcript="sabzi li", language_code="hi-IN")],
            b"UD_BAD": [TranscriptionResult(ok=True, transcript="tiffin diya 500", language_code="hi-IN")],
        }
    )
    llm = SequenceLLM(
        [
            # Properly asks for clarification with 0 entries.
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {"date": "2026-12-21", "type": "expense", "item": "sabzi", "quantity": None, "amount_inr": None}
                    ],
                }
            ),
            # Wrongly extracts a settled sale on an unpaid udhaar clip!
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {"date": "2026-12-21", "type": "sale", "item": "tiffin", "quantity": None, "amount_inr": 500}
                    ],
                }
            ),
        ]
    )

    report = evaluate.evaluate_clips(
        expectations=expectations,
        clips_dir=clips_dir,
        stt_provider=stt,
        llm_client=llm,
        stt_model="saaras:v4",
        stt_mode="codemix",
        stt_language_code="hi-IN",
        llm_model="gemini-3.5-flash-lite",
    )

    s = report["summary"]
    assert s["non_entry_clips_total"] == 2
    assert s["non_entry_clips_correct"] == 1
    assert s["non_entry_breakdown"] == {
        "needs_clarification": {"correct": 1, "total": 1},
        "cancelled": {"correct": 0, "total": 1},
    }
    assert s["extra_entries"] == 1
    assert s["wrong_extraction_clips"] == 1


def test_evaluate_retries_rate_limits_and_reports_them_separately(tmp_path: Path) -> None:
    clips_dir = tmp_path / "audio" / "eval"
    clips_dir.mkdir(parents=True)
    (clips_dir / "rl_recover.ogg").write_bytes(b"RL_OK")
    (clips_dir / "rl_fail.ogg").write_bytes(b"RL_FAIL")
    (clips_dir / "rl_llm.ogg").write_bytes(b"RL_LLM")

    csv_path = _write_csv(
        clips_dir / "expected.csv",
        [
            "rl_recover.ogg,2026-12-21,sale,tiffin,1,80,awaiting_confirmation",
            "rl_fail.ogg,2026-12-21,sale,chai,2,20,awaiting_confirmation",
            "rl_llm.ogg,2026-12-21,expense,sabzi,,100,awaiting_confirmation",
        ],
    )
    expectations = evaluate.load_expectations(csv_path)
    stt = MappingSTT(
        {
            b"RL_OK": [
                TranscriptionResult(ok=False, error_reason="stt_http_429", user_message=REPEAT_AUDIO_MESSAGE_HI),
                TranscriptionResult(ok=True, transcript="1 tiffin 80", language_code="hi-IN"),
            ],
            b"RL_FAIL": [
                TranscriptionResult(ok=False, error_reason="stt_http_429", user_message=REPEAT_AUDIO_MESSAGE_HI)
            ],
            b"RL_LLM": [TranscriptionResult(ok=True, transcript="sabzi 100", language_code="hi-IN")],
        }
    )
    llm = SequenceLLM(
        [
            json.dumps(
                {
                    "action": "add",
                    "entries": [
                        {"date": "2026-12-21", "type": "sale", "item": "tiffin", "quantity": 1, "amount_inr": 80}
                    ],
                }
            ),
            LLMRequestError("LLM API request failed: 429 Too Many Requests"),
            LLMRequestError("LLM API request failed: 429 Too Many Requests"),
        ]
    )
    sleeps: list[float] = []

    report = evaluate.evaluate_clips(
        expectations=expectations,
        clips_dir=clips_dir,
        stt_provider=stt,
        llm_client=llm,
        stt_model="saaras:v4",
        stt_mode="codemix",
        stt_language_code="hi-IN",
        llm_model="gemini-3.5-flash-lite",
        rate_limit_retries=1,
        rate_limit_delay_seconds=0.5,
        sleep_fn=sleeps.append,
    )

    s = report["summary"]
    assert sleeps == [0.5, 0.5, 0.5]
    assert s["total_clips"] == 3
    assert s["completely_correct_clips"] == 1
    assert s["rate_limit_clips"] == 2
    assert s["wrong_extraction_clips"] == 0
    assert len(report["rate_limit_errors"]) == 2
    assert report["wrong_extractions"] == []


def test_evaluate_main_exits_cleanly_when_csv_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = evaluate.main(["evaluate.py", "--csv", str(tmp_path / "missing.csv")])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "not found" in captured.err.lower()

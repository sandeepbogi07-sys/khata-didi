"""Evaluate voice-to-ledger accuracy on audio clips in a git-ignored folder against a CSV.

Default locations (all inside git-ignored audio/):
    Clips folder: audio/eval/
    Expected CSV: audio/eval/expected.csv
    JSON report:  audio/eval/report_<YYYY-MM-DD>_<stt_mode>.json

Copy data/synthetic/eval_expected_template.csv to audio/eval/expected.csv to get started.

Usage:
    .venv\\Scripts\\python.exe scripts/evaluate.py
    .venv\\Scripts\\python.exe scripts/evaluate.py --stt-mode transcribe
    .venv\\Scripts\\python.exe scripts/evaluate.py --clips-dir audio/eval --csv audio/eval/expected.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import load_settings, now_ist, today_ist
from app.extraction.consent import grant_consent
from app.extraction.conversation import MessageResponse, handle_message
from app.extraction.llm_client import (
    LLMClient,
    LLMConfigurationError,
    LLMRequestError,
    create_llm_client_from_settings,
)
from app.ledger.db import init_db
from app.ledger.models import LedgerEntry, decimal_to_json_number, to_decimal_inr
from app.speech.audio_cleanup import transcribe_and_delete_bytes
from app.speech.transcriber import (
    STTConfigurationError,
    SpeechToTextProvider,
    TranscriptionResult,
    create_sarvam_stt_from_env,
)

DEFAULT_CLIPS_DIR = Path("audio/eval")
DEFAULT_CSV_PATH = Path("audio/eval/expected.csv")

_MIME_BY_EXT = {
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
}


@dataclass(frozen=True)
class ExpectedEntry:
    type: str
    item: str | None
    quantity: float | None
    amount_inr: Decimal


@dataclass(frozen=True)
class ClipExpectation:
    clip_filename: str
    reference_date: date
    expected_status: str
    entries: list[ExpectedEntry] = field(default_factory=list)

    @property
    def is_non_entry(self) -> bool:
        return len(self.entries) == 0


@dataclass
class ClipResult:
    clip_filename: str
    is_non_entry: bool
    expected_status: str
    actual_status: str | None
    completely_correct: bool
    category: str  # ok | wrong_extraction | rate_limit | missing_clip | stt_error | error
    reason: str | None
    expected_count: int
    correct_type_amount: int
    correct_item: int
    expected_qty_count: int
    correct_qty: int
    missed_entries: list[dict[str, Any]] = field(default_factory=list)
    extra_entries: list[dict[str, Any]] = field(default_factory=list)
    stt_error_reason: str | None = None
    attempts_used: int = 1


def _fmt_ratio(num: int, denom: int) -> str:
    if denom == 0:
        return "0/0 (N/A)"
    pct = (num / denom) * 100.0
    return f"{num}/{denom} ({pct:.1f}%)"


def _parse_optional_qty(raw: str) -> float | None:
    text = raw.strip()
    if not text:
        return None
    val = float(text)
    return float(int(val)) if val.is_integer() else val


def _qty_equal(expected: float | None, actual: int | float | None) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    return abs(float(expected) - float(actual)) < 1e-6


def _item_norm(value: str | None) -> str:
    return (value or "").strip().lower()


def _is_rate_limit_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "too many requests" in text


def load_expectations(csv_path: Path, default_date: date | None = None) -> list[ClipExpectation]:
    """Load expected entries grouped by clip_filename from CSV."""
    fallback_date = default_date if default_date is not None else today_ist()
    grouped: dict[str, list[dict[str, str]]] = {}

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required_cols = {"clip_filename", "type", "item", "quantity", "amount_inr"}
        if reader.fieldnames is None or not required_cols.issubset(set(reader.fieldnames)):
            raise ValueError(
                f"CSV must contain columns: {', '.join(sorted(required_cols))}"
            )
        for row in reader:
            clip_name = (row.get("clip_filename") or "").strip()
            if not clip_name:
                continue
            grouped.setdefault(clip_name, []).append(row)

    expectations: list[ClipExpectation] = []
    for clip_name, rows in grouped.items():
        ref_date_raw = (rows[0].get("reference_date") or "").strip()
        ref_date = date.fromisoformat(ref_date_raw) if ref_date_raw else fallback_date
        status_raw = (rows[0].get("expected_status") or "").strip()

        entries: list[ExpectedEntry] = []
        for row in rows:
            entry_type = (row.get("type") or "").strip().lower()
            amount_raw = (row.get("amount_inr") or "").strip()
            if not entry_type and not amount_raw:
                continue
            if entry_type not in ("sale", "expense"):
                raise ValueError(f"Invalid type {entry_type!r} for clip {clip_name!r}")
            item_raw = (row.get("item") or "").strip() or None
            qty = _parse_optional_qty(row.get("quantity") or "")
            amount = to_decimal_inr(amount_raw)
            entries.append(
                ExpectedEntry(
                    type=entry_type,
                    item=item_raw,
                    quantity=qty,
                    amount_inr=amount,
                )
            )

        if not status_raw:
            status_raw = "awaiting_confirmation" if entries else "needs_clarification"
        expectations.append(
            ClipExpectation(
                clip_filename=clip_name,
                reference_date=ref_date,
                expected_status=status_raw,
                entries=entries,
            )
        )
    return expectations


def _expected_to_dict(entry: ExpectedEntry) -> dict[str, Any]:
    qty_out: int | float | None = None
    if entry.quantity is not None:
        qty_out = int(entry.quantity) if float(entry.quantity).is_integer() else entry.quantity
    return {
        "type": entry.type,
        "item": entry.item,
        "quantity": qty_out,
        "amount_inr": decimal_to_json_number(entry.amount_inr),
    }


def _actual_to_dict(entry: LedgerEntry) -> dict[str, Any]:
    return {
        "type": entry.type,
        "item": entry.item,
        "quantity": entry.quantity,
        "amount_inr": decimal_to_json_number(entry.amount_inr),
    }


def _transcribe_with_rate_limit_retry(
    audio_bytes: bytes,
    stt_provider: SpeechToTextProvider,
    *,
    suffix: str,
    mime_type: str | None,
    retries: int,
    delay_seconds: float,
    sleep_fn: Callable[[float], None],
) -> tuple[TranscriptionResult, int]:
    attempts = 0
    while True:
        attempts += 1
        result = transcribe_and_delete_bytes(
            audio_bytes,
            stt_provider,
            suffix=suffix,
            mime_type=mime_type,
        )
        if result.error_reason == "stt_http_429" and attempts <= retries:
            sleep_fn(delay_seconds * attempts)
            continue
        return result, attempts


def _extract_with_rate_limit_retry(
    *,
    db_path: Path,
    llm_client: LLMClient,
    user_id: str,
    message: str,
    reference_date: date,
    retries: int,
    delay_seconds: float,
    sleep_fn: Callable[[float], None],
) -> tuple[MessageResponse, int]:
    attempts = 0
    while True:
        attempts += 1
        try:
            response = handle_message(
                db_path=db_path,
                llm_client=llm_client,
                user_id=user_id,
                message=message,
                reference_date=reference_date,
            )
            return response, attempts
        except LLMRequestError as exc:
            if _is_rate_limit_error(exc) and attempts <= retries:
                sleep_fn(delay_seconds * attempts)
                continue
            raise


def _score_entries(
    expected_entries: list[ExpectedEntry],
    actual_entries: list[LedgerEntry],
) -> tuple[int, int, int, int, list[dict[str, Any]], list[dict[str, Any]]]:
    """Match expected vs actual deterministically by (type, amount_inr)."""
    remaining_actual: dict[tuple[str, Decimal], list[LedgerEntry]] = {}
    for entry in actual_entries:
        key = (entry.type, entry.amount_inr)
        remaining_actual.setdefault(key, []).append(entry)

    correct_type_amount = 0
    correct_item = 0
    expected_qty_count = 0
    correct_qty = 0
    missed: list[dict[str, Any]] = []

    for exp in expected_entries:
        if exp.quantity is not None:
            expected_qty_count += 1
        key = (exp.type, exp.amount_inr)
        bucket = remaining_actual.get(key)
        if not bucket:
            missed.append(_expected_to_dict(exp))
            continue

        # Prefer matching item+qty when duplicate (type, amount_inr) entries exist.
        best_idx = 0
        best_score = -1
        for idx, cand in enumerate(bucket):
            score = 0
            if _item_norm(exp.item) and _item_norm(exp.item) == _item_norm(cand.item):
                score += 2
            if exp.quantity is not None and _qty_equal(exp.quantity, cand.quantity):
                score += 1
            if score > best_score:
                best_score = score
                best_idx = idx
        matched = bucket.pop(best_idx)
        correct_type_amount += 1
        if exp.item is None or _item_norm(exp.item) == _item_norm(matched.item):
            correct_item += 1
        if exp.quantity is not None and _qty_equal(exp.quantity, matched.quantity):
            correct_qty += 1

    extra: list[dict[str, Any]] = []
    for bucket in remaining_actual.values():
        for leftover in bucket:
            extra.append(_actual_to_dict(leftover))

    return (
        correct_type_amount,
        correct_item,
        expected_qty_count,
        correct_qty,
        missed,
        extra,
    )


def evaluate_clips(
    *,
    expectations: list[ClipExpectation],
    clips_dir: Path,
    stt_provider: SpeechToTextProvider,
    llm_client: LLMClient,
    stt_model: str,
    stt_mode: str,
    stt_language_code: str,
    llm_model: str,
    rate_limit_retries: int = 2,
    rate_limit_delay_seconds: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run evaluation over all expected clips and return a structured report dictionary."""
    evaluated_at = now_ist()
    clip_results: list[ClipResult] = []

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, exp in enumerate(expectations, start=1):
            clip_path = clips_dir / exp.clip_filename
            expected_qty_total = sum(1 for e in exp.entries if e.quantity is not None)

            if not clip_path.is_file():
                clip_results.append(
                    ClipResult(
                        clip_filename=exp.clip_filename,
                        is_non_entry=exp.is_non_entry,
                        expected_status=exp.expected_status,
                        actual_status=None,
                        completely_correct=False,
                        category="missing_clip",
                        reason=f"Missing clip file in {clips_dir}",
                        expected_count=len(exp.entries),
                        correct_type_amount=0,
                        correct_item=0,
                        expected_qty_count=expected_qty_total,
                        correct_qty=0,
                        missed_entries=[_expected_to_dict(e) for e in exp.entries],
                        extra_entries=[],
                    )
                )
                continue

            audio_bytes = clip_path.read_bytes()
            suffix = clip_path.suffix.lower() or ".ogg"
            mime_type = _MIME_BY_EXT.get(suffix)
            stt_res, stt_attempts = _transcribe_with_rate_limit_retry(
                audio_bytes,
                stt_provider,
                suffix=suffix,
                mime_type=mime_type,
                retries=rate_limit_retries,
                delay_seconds=rate_limit_delay_seconds,
                sleep_fn=sleep_fn,
            )

            if not stt_res.ok or not stt_res.transcript:
                is_rl = stt_res.error_reason == "stt_http_429"
                clip_results.append(
                    ClipResult(
                        clip_filename=exp.clip_filename,
                        is_non_entry=exp.is_non_entry,
                        expected_status=exp.expected_status,
                        actual_status=None,
                        completely_correct=False,
                        category="rate_limit" if is_rl else "stt_error",
                        reason=(
                            "STT rate limit exceeded (HTTP 429)"
                            if is_rl
                            else f"STT failed ({stt_res.error_reason})"
                        ),
                        expected_count=len(exp.entries),
                        correct_type_amount=0,
                        correct_item=0,
                        expected_qty_count=expected_qty_total,
                        correct_qty=0,
                        missed_entries=[_expected_to_dict(e) for e in exp.entries],
                        extra_entries=[],
                        stt_error_reason=stt_res.error_reason,
                        attempts_used=stt_attempts,
                    )
                )
                continue

            db_path = tmp_root / f"eval_{idx}.db"
            init_db(db_path)
            user_id = f"eval-{idx}"
            grant_consent(db_path, user_id)

            try:
                response, llm_attempts = _extract_with_rate_limit_retry(
                    db_path=db_path,
                    llm_client=llm_client,
                    user_id=user_id,
                    message=stt_res.transcript,
                    reference_date=exp.reference_date,
                    retries=rate_limit_retries,
                    delay_seconds=rate_limit_delay_seconds,
                    sleep_fn=sleep_fn,
                )
            except Exception as exc:
                is_rl = _is_rate_limit_error(exc)
                clip_results.append(
                    ClipResult(
                        clip_filename=exp.clip_filename,
                        is_non_entry=exp.is_non_entry,
                        expected_status=exp.expected_status,
                        actual_status=None,
                        completely_correct=False,
                        category="rate_limit" if is_rl else "error",
                        reason=(
                            "LLM rate limit exceeded (HTTP 429)"
                            if is_rl
                            else f"Extraction error ({type(exc).__name__})"
                        ),
                        expected_count=len(exp.entries),
                        correct_type_amount=0,
                        correct_item=0,
                        expected_qty_count=expected_qty_total,
                        correct_qty=0,
                        missed_entries=[_expected_to_dict(e) for e in exp.entries],
                        extra_entries=[],
                        attempts_used=stt_attempts,
                    )
                )
                continue

            actual_entries = response.pending_entries
            (
                correct_ta,
                correct_item,
                qty_count,
                correct_qty,
                missed,
                extra,
            ) = _score_entries(exp.entries, actual_entries)

            status_ok = response.status == exp.expected_status
            completely_correct = status_ok and not missed and not extra
            reason: str | None = None
            if not completely_correct:
                parts: list[str] = []
                if not status_ok:
                    parts.append(
                        f"expected status={exp.expected_status}, got status={response.status}"
                    )
                if missed:
                    parts.append(f"{len(missed)} missed")
                if extra:
                    parts.append(f"{len(extra)} extra")
                reason = "; ".join(parts)

            clip_results.append(
                ClipResult(
                    clip_filename=exp.clip_filename,
                    is_non_entry=exp.is_non_entry,
                    expected_status=exp.expected_status,
                    actual_status=response.status,
                    completely_correct=completely_correct,
                    category="ok" if completely_correct else "wrong_extraction",
                    reason=reason,
                    expected_count=len(exp.entries),
                    correct_type_amount=correct_ta,
                    correct_item=correct_item,
                    expected_qty_count=qty_count,
                    correct_qty=correct_qty,
                    missed_entries=missed,
                    extra_entries=extra,
                    attempts_used=max(stt_attempts, llm_attempts),
                )
            )

    total_clips = len(clip_results)
    completely_correct_clips = sum(1 for r in clip_results if r.completely_correct)
    entry_clips = [r for r in clip_results if not r.is_non_entry]
    non_entry_clips = [r for r in clip_results if r.is_non_entry]
    non_entry_correct = sum(1 for r in non_entry_clips if r.completely_correct)

    total_expected_entries = sum(r.expected_count for r in clip_results)
    correct_type_amount_total = sum(r.correct_type_amount for r in clip_results)
    correct_item_total = sum(r.correct_item for r in clip_results)
    expected_qty_total = sum(r.expected_qty_count for r in clip_results)
    correct_qty_total = sum(r.correct_qty for r in clip_results)
    missed_total = sum(len(r.missed_entries) for r in clip_results)
    extra_total = sum(len(r.extra_entries) for r in clip_results)

    non_entry_breakdown: dict[str, dict[str, int]] = {}
    for res in non_entry_clips:
        bucket = non_entry_breakdown.setdefault(res.expected_status, {"correct": 0, "total": 0})
        bucket["total"] += 1
        if res.completely_correct:
            bucket["correct"] += 1

    wrong_extractions = [asdict(r) for r in clip_results if r.category == "wrong_extraction"]
    rate_limit_errors = [asdict(r) for r in clip_results if r.category == "rate_limit"]
    other_failures = [
        asdict(r)
        for r in clip_results
        if r.category in ("missing_clip", "stt_error", "error")
    ]
    category_counts = Counter(r.category for r in clip_results)

    return {
        "metadata": {
            "date": evaluated_at.date().isoformat(),
            "evaluated_at_ist": evaluated_at.isoformat(),
            "stt_model": stt_model,
            "stt_mode": stt_mode,
            "stt_language_code": stt_language_code,
            "llm_model": llm_model,
        },
        "summary": {
            "total_clips": total_clips,
            "completely_correct_clips": completely_correct_clips,
            "entry_clips_total": len(entry_clips),
            "entry_clips_correct": sum(1 for r in entry_clips if r.completely_correct),
            "non_entry_clips_total": len(non_entry_clips),
            "non_entry_clips_correct": non_entry_correct,
            "non_entry_breakdown": non_entry_breakdown,
            "total_expected_entries": total_expected_entries,
            "correct_type_and_amount": correct_type_amount_total,
            "correct_item": correct_item_total,
            "expected_quantity_entries": expected_qty_total,
            "correct_quantity": correct_qty_total,
            "missed_entries": missed_total,
            "extra_entries": extra_total,
            "wrong_extraction_clips": category_counts.get("wrong_extraction", 0),
            "rate_limit_clips": category_counts.get("rate_limit", 0),
            "missing_clips": category_counts.get("missing_clip", 0),
            "stt_error_clips": category_counts.get("stt_error", 0),
            "other_error_clips": category_counts.get("error", 0),
        },
        "wrong_extractions": wrong_extractions,
        "rate_limit_errors": rate_limit_errors,
        "other_failures": other_failures,
        "results": [asdict(r) for r in clip_results],
    }


def format_report_text(report: dict[str, Any]) -> str:
    meta = report["metadata"]
    s = report["summary"]
    lines = [
        "=== Khata Didi Accuracy Report ===",
        f"Date (IST): {meta['date']}",
        f"STT Model / Mode: {meta['stt_model']} / {meta['stt_mode']} ({meta['stt_language_code']})",
        f"LLM Model: {meta['llm_model']}",
        "",
        f"Completely correct clips: {_fmt_ratio(s['completely_correct_clips'], s['total_clips'])}",
        f"Entry clips correct:      {_fmt_ratio(s['entry_clips_correct'], s['entry_clips_total'])}",
        f"Non-entry clips correct:  {_fmt_ratio(s['non_entry_clips_correct'], s['non_entry_clips_total'])}",
    ]
    for status_name, counts in sorted(s["non_entry_breakdown"].items()):
        lines.append(
            f"  - {status_name}: {_fmt_ratio(counts['correct'], counts['total'])}"
        )

    lines.extend(
        [
            "",
            f"Type + Amount accuracy:   {_fmt_ratio(s['correct_type_and_amount'], s['total_expected_entries'])}",
            f"Item accuracy:            {_fmt_ratio(s['correct_item'], s['total_expected_entries'])}",
            f"Quantity accuracy:        {_fmt_ratio(s['correct_quantity'], s['expected_quantity_entries'])}",
            f"Missed entries:           {s['missed_entries']}",
            f"Extra entries:            {s['extra_entries']}",
            "",
            f"Wrong extractions:        {_fmt_ratio(s['wrong_extraction_clips'], s['total_clips'])}",
            f"Rate-limit errors (429):  {_fmt_ratio(s['rate_limit_clips'], s['total_clips'])}",
            f"Missing clips:            {_fmt_ratio(s['missing_clips'], s['total_clips'])}",
            f"STT errors (non-429):     {_fmt_ratio(s['stt_error_clips'], s['total_clips'])}",
            f"Other errors:             {_fmt_ratio(s['other_error_clips'], s['total_clips'])}",
        ]
    )

    if report["wrong_extractions"]:
        lines.append("\n--- Wrong Extractions ---")
        for item in report["wrong_extractions"]:
            lines.append(
                f"- {item['clip_filename']}: {item['reason']} "
                f"| missed={item['missed_entries']} extra={item['extra_entries']}"
            )

    if report["rate_limit_errors"]:
        lines.append("\n--- Rate-Limit Errors (separate from wrong extractions) ---")
        for item in report["rate_limit_errors"]:
            lines.append(
                f"- {item['clip_filename']}: {item['reason']} (attempts={item['attempts_used']})"
            )

    if report["other_failures"]:
        lines.append("\n--- Missing / STT / Other Failures ---")
        for item in report["other_failures"]:
            lines.append(f"- {item['clip_filename']} [{item['category']}]: {item['reason']}")

    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Khata Didi voice-to-ledger accuracy.")
    parser.add_argument("--clips-dir", default=str(DEFAULT_CLIPS_DIR))
    parser.add_argument("--csv", dest="csv_path", default=str(DEFAULT_CSV_PATH))
    parser.add_argument("--stt-mode", default=None, help="Override STT_MODE (e.g. codemix or transcribe).")
    parser.add_argument("--json-out", default=None, help="Optional JSON report path (default inside audio/eval/).")
    parser.add_argument("--rate-limit-retries", type=int, default=2)
    parser.add_argument("--rate-limit-delay", type=float, default=2.0)
    args = parser.parse_args(argv[1:])

    clips_dir = Path(args.clips_dir)
    csv_path = Path(args.csv_path)
    if not csv_path.is_file():
        print(
            f"Expected CSV not found: {csv_path}\n"
            "Copy data/synthetic/eval_expected_template.csv to audio/eval/expected.csv and fill in your clips.",
            file=sys.stderr,
        )
        return 1

    try:
        expectations = load_expectations(csv_path)
    except ValueError as exc:
        print(f"Invalid CSV: {exc}", file=sys.stderr)
        return 1

    settings = load_settings()
    if args.stt_mode:
        os.environ["STT_MODE"] = args.stt_mode

    try:
        stt = create_sarvam_stt_from_env()
        llm = create_llm_client_from_settings(settings)
    except (STTConfigurationError, LLMConfigurationError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    report = evaluate_clips(
        expectations=expectations,
        clips_dir=clips_dir,
        stt_provider=stt,
        llm_client=llm,
        stt_model=stt.model,
        stt_mode=stt.mode,
        stt_language_code=stt.language_code,
        llm_model=settings.llm_model or "",
        rate_limit_retries=args.rate_limit_retries,
        rate_limit_delay_seconds=args.rate_limit_delay,
    )

    print(format_report_text(report))

    out_path = (
        Path(args.json_out)
        if args.json_out
        else clips_dir / f"report_{report['metadata']['date']}_{stt.mode}.json"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved JSON report to: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

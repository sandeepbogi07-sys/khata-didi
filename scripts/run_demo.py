"""Interactive end-to-end terminal demo script for screen recording (zero secrets printed).

Usage:
    .venv\\Scripts\\python.exe scripts/run_demo.py
    .venv\\Scripts\\python.exe scripts/run_demo.py --auto
    .venv\\Scripts\\python.exe scripts/run_demo.py --audio "$HOME\\Downloads\\sample.mp3" --auto
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config import load_settings, today_ist
from app.extraction.conversation import handle_message
from app.extraction.llm_client import LLMConfigurationError, create_llm_client_from_settings
from app.ledger.db import init_db
from app.passport import build_passport, get_summary, load_synthetic_tiffin_data
from app.passport.synthetic_loader import SYNTHETIC_USER_ID
from app.speech.audio_cleanup import transcribe_and_delete_bytes
from app.speech.synthesizer import TTSConfigurationError, create_sarvam_tts_from_env
from app.speech.transcriber import STTConfigurationError, create_sarvam_stt_from_env


def _banner(title: str) -> None:
    line = "=" * 68
    print(f"\n{line}\n  {title}\n{line}")


def _pause(auto: bool, delay: float = 1.5) -> None:
    if auto:
        time.sleep(delay)
    else:
        try:
            input("\n[Press Enter for next scene...] ")
        except EOFError:
            pass


def _show_turn(label: str, user_msg: str, reply: str, status: str) -> None:
    print(f"\n[{label}] User: {user_msg}")
    print(f"Khata Didi ({status}):\n{reply}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Run a clean Khata Didi demo walkthrough.")
    parser.add_argument("--auto", action="store_true", help="Auto-advance scenes without waiting for Enter.")
    parser.add_argument("--audio", default=None, help="Optional audio clip path for live Sarvam STT scene.")
    args = parser.parse_args(argv[1:])

    settings = load_settings()
    try:
        llm = create_llm_client_from_settings(settings)
    except LLMConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    ref_date = today_ist()
    print("KHATA DIDI — LIVE END-TO-END DEMO (temporary DB, synthetic data)")
    print(f"Date (IST): {ref_date.isoformat()} | LLM: {settings.llm_model}")

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        db_path = tmp_root / "demo.db"
        out_dir = Path("data/generated")
        init_db(db_path)
        demo_user = "demo-didi"

        # Scene 1: Consent gate
        _banner("Scene 1/7: Hindi Consent Gate (Before Any AI Call)")
        r = handle_message(db_path=db_path, llm_client=llm, user_id=demo_user, message="Namaste", reference_date=ref_date)
        _show_turn("1a", "Namaste", r.reply, r.status)
        r = handle_message(db_path=db_path, llm_client=llm, user_id=demo_user, message="haan", reference_date=ref_date)
        _show_turn("1b", "haan", r.reply, r.status)
        _pause(args.auto)

        # Scene 2: Extraction + correction + confirmation + Python totals
        _banner("Scene 2/7: Extraction -> Correction -> 'Haan.' -> Python Totals")
        r = handle_message(
            db_path=db_path,
            llm_client=llm,
            user_id=demo_user,
            message="Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki.",
            reference_date=ref_date,
        )
        _show_turn("2a", "Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki.", r.reply, r.status)

        r = handle_message(
            db_path=db_path,
            llm_client=llm,
            user_id=demo_user,
            message="Haan, sabzi 350 ki thi",
            reference_date=ref_date,
        )
        _show_turn("2b (NOT saved yet!)", "Haan, sabzi 350 ki thi", r.reply, r.status)

        r = handle_message(
            db_path=db_path,
            llm_client=llm,
            user_id=demo_user,
            message="Haan.",
            reference_date=ref_date,
        )
        _show_turn("2c (saved!)", "Haan.", r.reply, r.status)
        _pause(args.auto)

        # Scene 3: Hindi numbers, "kal", and udhaar safety
        _banner("Scene 3/7: Hindi Numbers, 'kal' & Udhaar Safety Rules")
        for idx, text in enumerate(
            [
                "Kal baarah tiffin aath sau ke bike, dedh sau ki sabzi li.",
                "Ramesh ko 500 ka tiffin udhaar diya, abhi paise nahi mile.",
                "Ramesh ko 500 ka maal diya, 200 mil gaye, baaki udhaar.",
            ],
            start=1,
        ):
            u = f"demo-safety-{idx}"
            handle_message(db_path=db_path, llm_client=llm, user_id=u, message="hi", reference_date=ref_date)
            handle_message(db_path=db_path, llm_client=llm, user_id=u, message="haan", reference_date=ref_date)
            r = handle_message(db_path=db_path, llm_client=llm, user_id=u, message=text, reference_date=ref_date)
            _show_turn(f"3.{idx}", text, r.reply, r.status)
        _pause(args.auto)

        # Scene 4: Sarvam STT & TTS
        _banner("Scene 4/7: Sarvam Speech-to-Text & Hindi Voice Reply (TTS)")
        if args.audio and Path(args.audio).is_file():
            try:
                stt = create_sarvam_stt_from_env()
                audio_path = Path(args.audio)
                res = transcribe_and_delete_bytes(
                    audio_path.read_bytes(), stt, suffix=audio_path.suffix or ".ogg", mime_type=None
                )
                print(f"STT ok={res.ok} transcript={res.transcript!r}")
            except STTConfigurationError as exc:
                print(f"STT skipped: {exc}")
        else:
            print("Pass --audio path/to/clip.ogg to run live Sarvam STT inside the demo.")

        try:
            tts = create_sarvam_tts_from_env()
            tts_res = tts.synthesize("Save ho gaya. Aaj ki bikri 800 rupaye, kharcha 350 rupaye.")
            if tts_res.ok and tts_res.audio_bytes:
                tts_out = Path("audio/eval/demo_reply.ogg")
                tts_out.parent.mkdir(parents=True, exist_ok=True)
                tts_out.write_bytes(tts_res.audio_bytes)
                print(f"TTS ok=True wrote {len(tts_res.audio_bytes)} bytes -> {tts_out}")
            else:
                print(f"TTS ok=False reason={tts_res.error_reason}")
        except TTSConfigurationError:
            print("TTS skipped (TTS_API_KEY not configured).")
        _pause(args.auto)

        # Scene 5: Synthetic 6-week summary + 1-page Hindi Business Passport PDF
        _banner("Scene 5/7: 6-Week Synthetic Summary & 1-Page Hindi PDF Passport")
        load_synthetic_tiffin_data(db_path, reset=True)
        handle_message(db_path=db_path, llm_client=llm, user_id=SYNTHETIC_USER_ID, message="hi", reference_date=ref_date)
        handle_message(db_path=db_path, llm_client=llm, user_id=SYNTHETIC_USER_ID, message="haan", reference_date=ref_date)
        r_sum = handle_message(
            db_path=db_path, llm_client=llm, user_id=SYNTHETIC_USER_ID, message="summary", reference_date=ref_date
        )
        print(r_sum.reply)
        try:
            p = build_passport(
                SYNTHETIC_USER_ID,
                db_path=db_path,
                output_dir=out_dir,
                business_profile={
                    "business_name": "Lakshmi Tiffin (Synthetic)",
                    "business_type": "Home Tiffin Service",
                    "city_or_district": "Indore",
                },
            )
            print(f"\nGenerated {p['page_count']}-page PDF: {p['pdf_path']}")
        except RuntimeError as exc:
            print(f"\nPDF generation skipped: {exc}")
        _pause(args.auto)

        # Scene 6: Schemes & Mudra Loan Draft
        _banner("Scene 6/7: Cited Government Schemes & PMMY Mudra Loan Draft")
        r_sch = handle_message(
            db_path=db_path, llm_client=llm, user_id=SYNTHETIC_USER_ID, message="scheme", reference_date=ref_date
        )
        print(r_sch.reply)
        print()
        r_loan = handle_message(
            db_path=db_path,
            llm_client=llm,
            user_id=SYNTHETIC_USER_ID,
            message="mudra",
            reference_date=ref_date,
            output_dir=out_dir,
        )
        print(r_loan.reply)
        _pause(args.auto)

        # Scene 7: band karo & delete my data
        _banner("Scene 7/7: Withdraw Consent ('band karo') & Delete My Data")
        r_bk = handle_message(
            db_path=db_path, llm_client=llm, user_id=SYNTHETIC_USER_ID, message="band karo", reference_date=ref_date
        )
        _show_turn("7a", "band karo", r_bk.reply, r_bk.status)
        r_d1 = handle_message(
            db_path=db_path, llm_client=llm, user_id=SYNTHETIC_USER_ID, message="delete my data", reference_date=ref_date
        )
        _show_turn("7b", "delete my data", r_d1.reply, r_d1.status)
        r_d2 = handle_message(
            db_path=db_path,
            llm_client=llm,
            user_id=SYNTHETIC_USER_ID,
            message="haan delete",
            reference_date=ref_date,
            output_dir=out_dir,
        )
        _show_turn("7c", "haan delete", r_d2.reply, r_d2.status)

    _banner("DEMO COMPLETE — 0 secrets printed, temporary DB cleaned up!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

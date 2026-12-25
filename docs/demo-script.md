# Khata Didi — 3–5 Minute Demo Video Script

> **Privacy check before recording:** Never show `.env`, API keys, personal phone numbers, or real customer names on screen. Use synthetic data or Meta's test WhatsApp number.

## 0:00 – 0:30 | Problem & Intro
- **Show:** Title slide or [README.md](file:///c:/Users/sande/khata-didi/README.md).
- **Say:** "Millions of informal women micro-entrepreneurs in India track daily sales and expenses in memory or paper notebooks. Without structured records, it's hard to prove income, find suitable government schemes, or apply for a Mudra loan. **Khata Didi** turns a simple Hindi or Hinglish WhatsApp voice note into confirmed business records, a Business Passport PDF, scheme matches with official sources, and a draft Mudra loan application — with **all arithmetic done strictly in Python, never by the LLM**."

## 0:30 – 1:15 | Consent & Privacy First
- **Show:** WhatsApp chat with Meta's test number. Send first message `"Namaste"`.
- **Expected:** Short Hindi consent prompt explaining business records/summary/loan draft purpose, outside AI processing, immediate audio deletion, no raw phone number storage (HMAC-hashed `user_id`), and `"band karo"` withdrawal.
- **Say:** "Before any audio is downloaded or sent to an AI service, Khata Didi asks for explicit consent in simple Hindi. Users can withdraw anytime with `band karo`."
- **Action:** Reply `"haan"` → receives welcome prompt (never saves any draft).

## 1:15 – 2:30 | Voice Note → Draft → Correction → Confirm
- **Action 1:** Send a short WhatsApp voice note (<30s): *"Aaj 12 tiffin bike, 800 aaye, sabzi 300 ki."*
- **Show:** Reply displays `Maine suna: "..."`, lists `Bikri tiffin x12 ₹800` and `Kharcha sabzi ₹300`, asks for `"haan"`. Emphasize **nothing is saved yet**.
- **Action 2:** Send a correction: `"Haan, sabzi 350 ki thi"` → point out that even though the message started with `"haan"`, it is treated as a **correction**, NOT confirmation!
- **Action 3:** Send `"Haan."` (or voice note `"हाँ"`) → saved to SQLite! Shows Python-calculated totals (`Bikri ₹800, Kharcha ₹350, Bachat ₹450`).
- **Action 4 (quick safety flash):** Show a screenshot or `try_live.py` output for:
  - Unpaid udhaar (`"Ramesh ko 500 ka tiffin udhaar diya, abhi paise nahi mile"`) → excluded with simple Hindi notice.
  - Partial payment (`"500 ka maal, 200 mil gaye, baaki udhaar"`) → keeps only `₹200`, never computes subtraction.

## 2:30 – 3:45 | Summary, Business Passport PDF, Schemes & Mudra Draft
- **Show:** Chat commands (using the seeded synthetic 6-week tiffin dataset for rich visuals, clearly labelled **synthetic**):
  1. `"summary"` → deterministic totals, best sellers, weekly Hindi insight, self-reported disclaimer.
  2. `"passport"` → 1-page Hindi **Business Passport PDF** delivered right inside WhatsApp! Open the PDF briefly to show Devanagari text and `"self-reported, not verified"` disclaimer.
  3. `"scheme"` → official scheme/registration matches with **"may be eligible"** wording and official government source URLs.
  4. `"mudra"` → draft PMMY Mudra loan summary, missing fields, and document checklist.

## 3:45 – 4:15 | Architecture, Accuracy & Privacy Controls
- **Show:** Mermaid diagram in [docs/architecture.md](file:///c:/Users/sande/khata-didi/docs/architecture.md) and a sample `scripts/evaluate.py` report (counts + percentages, item/quantity accuracy, non-entry separate reporting, `429` retry handling).
- **Say:** "We built deterministic evaluation in `scripts/evaluate.py` to compare Sarvam's `codemix` and `transcribe` modes on real clips stored inside git-ignored `audio/eval/`."

## 4:15 – 4:45 | Data Control (`band karo` & `delete my data`) & Wrap-Up
- **Action:** Send `"delete my data"` → show the two-step Hindi confirmation prompt → reply `"haan delete"` → confirms entries, drafts, consent, and generated PDFs for **only this user** are erased.
- **Close:** "130+ automated tests cover extraction, udhaar edge cases, Sarvam STT/TTS, WhatsApp security, consent, evaluation, PDF generation, and Member B's deterministic scheme/loan logic. Thank you!"

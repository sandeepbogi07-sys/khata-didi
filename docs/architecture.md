# Architecture

Khata Didi turns Hindi or Hinglish text and WhatsApp voice notes into confirmed SQLite ledger entries, deterministic financial summaries, a 1-page Business Passport PDF, cited government scheme matches, and a draft Mudra loan application.

## End-to-End Flow

```mermaid
flowchart TD
    U["Business Owner (WhatsApp)"] -->|"GET/POST /webhook/whatsapp"| WH["app/channels/webhook.py<br/>Verify token + X-Hub-Signature-256"]
    WH -->|"200 OK immediately"| BG["app/channels/processor.py<br/>Per-user lock + SQLite dedup + HMAC user_id"]
    BG --> C{"Consent granted?<br/>app/extraction/consent.py"}
    C -->|"No"| CP["Send short Hindi consent prompt<br/>(no STT / no LLM call)"]
    C -->|"band karo"| CW["Withdraw consent + discard draft<br/>(keep saved entries)"]
    BG -->|"delete my data"| DEL["Two-step delete confirmation<br/>app/passport/privacy.py"]
    C -->|"Yes (voice)"| DL["Meta Cloud API 2-step media download"]
    DL --> STT["app/speech/transcriber.py<br/>Sarvam STT (saaras:v4, 30s limit)<br/>Delete temp audio in finally"]
    STT -->|"transcript"| CONV["app/extraction/conversation.py"]
    C -->|"Yes (text)"| CONV
    CONV -->|"summary / passport / scheme / loan"| B["Member B Modules (deterministic Python)"]
    B --> P["app/passport/ (summary, PDF, weekly insight)"]
    B --> S["app/schemes/ (cited rules + URLs)"]
    B --> M["app/applications/ (Mudra loan draft)"]
    CONV -->|"free text"| EX["app/extraction/extractor.py<br/>LLM JSON + udhaar/partial/kal checks"]
    EX -->|"ask if unclear / wait for haan"| DB[("SQLite<br/>ledger_entries, pending_drafts,<br/>user_consents, processed_whatsapp_messages")]
    CONV -->|"exact haan"| DB
    DB --> CALC["app/ledger/calculations.py<br/>Python Decimal totals (no LLM math)"]
    CONV --> REPLY["Send text reply first"]
    REPLY -->|"if ENABLE_VOICE_REPLIES=true & voice input"| TTS["app/speech/synthesizer.py<br/>Sarvam TTS (bulbul:v3, OGG/Opus)"]
    TTS --> REPLY
```

## Module Ownership

| Path | Owner | Responsibility |
| --- | --- | --- |
| `app/channels/` | Member A | Meta WhatsApp Cloud API webhook, signature check, HMAC `user_id`, dedup, per-user locks, media upload/download |
| `app/speech/` | Member A | Replaceable Sarvam STT (`saaras:v4`, 30s check, guaranteed temp deletion) & Sarvam TTS (`bulbul:v3`, OGG/Opus) |
| `app/extraction/` | Member A | Consent gate, `"band karo"`, chat commands, LLM JSON extraction, validation, confirmation & correction flow |
| `app/ledger/` | Shared | SQLite schema (`ledger_entries`, `pending_drafts`), exact integer paise storage, Python-only `Decimal` totals |
| `app/passport/` | Member B | Summaries, Hindi 1-page Business Passport PDF, weekly insights, synthetic dataset loader, `delete_user_data` |
| `app/schemes/` | Member B | Official scheme documents retrieval & written eligibility rules (`may be eligible`) |
| `app/applications/` | Member B | Draft PMMY Mudra loan builder |
| `scripts/` | Member A | Live smoke helpers (`try_live.py`, `try_stt.py`, `try_tts.py`) and accuracy evaluator (`evaluate.py`) |

## Core Safety & Design Rules

- **Code-only arithmetic:** All totals, net cash flow, summaries, and scheme rules run strictly in deterministic Python code — never in the LLM.
- **No guessing:** Missing/unclear amount or `type` triggers a clarifying question. Unpaid `udhaar` entries are excluded with a simple Hindi notice; partial payments record only the explicitly stated received/paid amount.
- **Explicit confirmation:** Nothing enters `ledger_entries` until the user replies `"haan"` (including spoken/Devanagari variants like `"Haan."`, `"हाँ"`, `"हां"`). Longer sentences starting with `"haan"` (such as `"Haan, sabzi 350 ki thi"`) are treated as corrections, never confirmation.
- **Consent & privacy:** Short Hindi consent is required before any STT/LLM call or draft creation. Audio temp files are deleted in `finally`. Phone numbers are HMAC-SHA256 hashed (`wa_<hex>`). Message text, phone numbers, audio bytes, and API keys are never logged. Dev endpoints (`POST /message`, `GET /totals`) stay disabled by default (`404`) unless enabled with `ENABLE_DEV_ENDPOINTS=true` and `X-Dev-API-Key`.
- **Self-reported disclaimers:** Summaries, PDFs, scheme matches, and Mudra drafts clearly state that records are self-reported and approval is never guaranteed.

# Architecture

> **Status:** Scaffold only — features described below are planned and not yet implemented.

## Overview

Khata Didi converts a Hindi voice note sent on WhatsApp (with Telegram as a fallback channel) into:

1. A **confirmed ledger entry** stored in SQLite
2. A **Business Passport** PDF summary
3. A **government scheme match** backed by cited official source documents
4. A **draft Mudra loan application**

## Planned Pipeline

```text
WhatsApp / Telegram voice note
        │
        ▼
  app/channels/      Webhook ingestion and outbound replies
        │
        ▼
  app/speech/        Speech-to-text (Hindi audio → text) & text-to-speech
        │
        ▼
  app/extraction/    LLM extracts structured JSON candidate entries + confirmation flow
        │
        ▼
  app/ledger/        SQLite models & deterministic code-only arithmetic
        │
        ├──▶ app/passport/      Business Passport PDF generation
        ├──▶ app/schemes/       Scheme retrieval with source URLs & written eligibility rules
        └──▶ app/applications/  Draft Mudra loan application builder
```

## Core Design Rule: Code-Only Arithmetic

- The LLM is only used for **language understanding** (turning Hindi speech transcripts into structured candidate JSON fields) and **clear user-facing wording**.
- **All calculations** — line totals, daily/monthly revenue, expenses, cash flow, profit, balances, and eligibility thresholds — are computed strictly in deterministic Python code inside `app/ledger/` and `app/schemes/`.
- No ledger entry is finalized until the user explicitly confirms the extracted values.

## Tech Stack

- **Language:** Python 3.11+ (current local setup verified on Python 3.14.4; Python 3.11 recommended for parity)
- **API:** FastAPI + Uvicorn
- **Storage:** SQLite
- **Testing:** pytest + httpx (`TestClient`)

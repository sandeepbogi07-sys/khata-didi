# Khata Didi

> **Status:** End-to-end prototype implemented and merged on `member-a` (WhatsApp Cloud API webhook, Sarvam STT/TTS, Hindi consent & `"band karo"`, LLM extraction with `"haan"` confirmation, SQLite ledger & deterministic calculations, 1-page Hindi Business Passport PDF, cited scheme matching, draft Mudra loan application, and `delete my data`). See [docs/setup.md](docs/setup.md), [docs/architecture.md](docs/architecture.md), and [docs/demo-script.md](docs/demo-script.md).

## Problem

Millions of small and micro-business owners in India—especially women entrepreneurs—manage sales, expenses, and credit informally in memory or paper notebooks. Without structured financial records, it is hard to prove business income, identify suitable government schemes, or prepare loan applications like Mudra.

## Solution

**Khata Didi** turns a simple Hindi voice note sent on **WhatsApp** (with **Telegram** as a fallback) into:

1. A **confirmed ledger entry** (verified with the user before saving)
2. A **Business Passport** PDF summarizing business activity
3. A **government scheme match** with its official source URL and written eligibility rules
4. A **draft Mudra loan application**

**Key rule:** *All arithmetic is performed deterministically in Python code — never by the LLM.*

## Architecture

```text
app/
├── main.py            # FastAPI app with GET /health endpoint
├── channels/          # WhatsApp and Telegram webhooks (planned)
├── speech/            # Speech-to-text and text-to-speech (planned)
├── extraction/        # LLM-to-JSON ledger extraction & confirmation flow (planned)
├── ledger/            # SQLite models and code-only calculations (planned)
├── passport/          # Business Passport PDF generation (planned)
├── schemes/           # Scheme retrieval and written eligibility rules (planned)
└── applications/      # Draft Mudra loan application (planned)

data/
├── synthetic/         # Clearly labelled sample/synthetic data
└── schemes/           # Official scheme documents with source URLs

tests/                 # pytest suite (currently /health test only)
docs/
├── architecture.md    # Pipeline overview and design rules
└── privacy.md         # Privacy, audio handling, and data guidelines
```

See [docs/architecture.md](docs/architecture.md) and [docs/privacy.md](docs/privacy.md) for more detail.

## Tech Stack

- **Python** (target: Python 3.11)
- **FastAPI** + **Uvicorn**
- **SQLite**
- **pytest** + **httpx**

## Local Setup

1. **Clone the repository**
   ```powershell
   git clone https://github.com/sandeepbogi07-sys/khata-didi.git
   cd khata-didi
   ```

2. **Create and activate a virtual environment**
   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```
   *(If Python 3.11 is not installed, `python -m venv .venv` will use your default Python interpreter.)*

3. **Install dependencies**
   ```powershell
   pip install -r requirements.txt
   ```

4. **Configure environment variables**
   ```powershell
   Copy-Item .env.example .env
   ```
   Fill in placeholder values locally as features are added. Never commit `.env` or real API keys.

5. **Run the API server**
   ```powershell
   uvicorn app.main:app --reload
   ```
   Visit `http://127.0.0.1:8000/health` to verify `{"status": "ok", "service": "khata-didi"}`.

6. **Run tests**
   ```powershell
   pytest
   ```

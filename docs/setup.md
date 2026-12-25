# Setup, Run Guide & Known Limitations

## 1. Local Setup

```powershell
git clone https://github.com/sandeepbogi07-sys/khata-didi.git
cd khata-didi
py -3.11 -m venv .venv   # or: python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Open `.env` with `notepad .env` and fill in your local keys (**never commit `.env` or paste keys into chat/screenshots**).

Generate random local secrets (run once per variable):

```powershell
.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
```

### Environment Variables (`.env`)

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | SQLite URL (default `sqlite:///./khata_didi.db`) |
| `ENABLE_DEV_ENDPOINTS` | Keep `false` normally; set `true` only for local `POST /message` & `GET /totals` testing |
| `DEV_API_KEY` | Required `X-Dev-API-Key` header when `ENABLE_DEV_ENDPOINTS=true` |
| `LLM_BASE_URL` | OpenAI-compatible base URL (example: `https://generativelanguage.googleapis.com/v1beta/openai/`) |
| `LLM_MODEL` | Active model (example: `gemini-3.5-flash-lite`) |
| `LLM_API_KEY` | LLM API key |
| `STT_BASE_URL` / `STT_MODEL` / `STT_LANGUAGE_CODE` / `STT_MODE` / `STT_API_KEY` | Sarvam STT (`saaras:v4`, `hi-IN`, `codemix` or `transcribe`) |
| `ENABLE_VOICE_REPLIES` / `TTS_*` | Optional Sarvam TTS (`bulbul:v3`, `opus`, `16000` Hz). Disabled by default (`false`) |
| `WHATSAPP_VERIFY_TOKEN` / `WHATSAPP_APP_SECRET` / `WHATSAPP_ACCESS_TOKEN` / `WHATSAPP_PHONE_NUMBER_ID` / `WHATSAPP_GRAPH_API_VERSION` | Meta WhatsApp Cloud API (`v25.0`) |
| `USER_ID_HMAC_SECRET` | Secret key used to HMAC-hash WhatsApp sender numbers into `wa_<hex>` |

## 2. Run the Server & Connect WhatsApp (Meta Test Number)

1. Start FastAPI:
   ```powershell
   .venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```
2. Open an HTTPS tunnel in a second terminal:
   - Cloudflare Quick Tunnel: `cloudflared tunnel --url http://localhost:8000`
   - or ngrok: `ngrok http 8000`
3. In the Meta App Dashboard → **WhatsApp → Configuration → Webhook**:
   - **Callback URL:** `https://<tunnel-url>/webhook/whatsapp`
   - **Verify Token:** exact value of `WHATSAPP_VERIFY_TOKEN`
   - Click **Verify and save**, then subscribe to the **`messages`** webhook field.
4. Keep `ENABLE_DEV_ENDPOINTS=false` whenever a public tunnel is running.

## 3. Supported WhatsApp Commands

| Command (Hindi / Hinglish / English) | What it does |
| --- | --- |
| Any sale/expense text or voice note (≤30s) | Extracts draft entries, shows what was heard (for voice), asks for `"haan"` |
| `"haan"` / `"Haan."` / `"हाँ"` / `"हां"` | Confirms and saves pending draft entries to SQLite (shows Python totals) |
| `"nahi"` / `"cancel"` / `"नहीं"` | Discards pending draft without saving |
| `"summary"` / `"hisaab"` / `"हिसाब"` | Deterministic summary + top items + weekly Hindi insight |
| `"passport"` / `"pdf"` / `"पासपोर्ट"` | Builds & sends the 1-page Hindi Business Passport PDF |
| `"scheme"` / `"yojana"` / `"योजना"` | Scheme & registration matches with official URLs (`may be eligible` wording) |
| `"loan"` / `"mudra"` / `"लोन"` / `"मुद्रा"` | Draft PMMY Mudra loan summary, missing fields & document checklist |
| `"band karo"` / `"बंद करो"` | Withdraws consent, discards pending draft, keeps saved entries safe |
| `"delete my data"` / `"mera data delete karo"` | Asks confirmation, then permanently deletes user's entries, drafts, consents & files (works even after `"band karo"`) |

## 4. Testing & Live Helper Scripts

```powershell
# Full unit & integration test suite (mocked APIs)
.venv\Scripts\python.exe -m pytest -v

# Live LLM extraction smoke test (temp DB)
.venv\Scripts\python.exe scripts/try_live.py

# Live Sarvam STT (+ optional LLM extraction on temp DB)
.venv\Scripts\python.exe scripts/try_stt.py path\to\clip.ogg --extract

# Live Sarvam TTS voice reply preview
.venv\Scripts\python.exe scripts/try_tts.py "Save ho gaya. Aaj ki bikri 800 rupaye."

# Accuracy evaluation on git-ignored audio/eval/ clips + expected.csv
.venv\Scripts\python.exe scripts/evaluate.py --stt-mode codemix
.venv\Scripts\python.exe scripts/evaluate.py --stt-mode transcribe
```

## 5. Known Limitations

- **Voice duration limit:** Sarvam's synchronous REST API accepts audio up to **30 seconds**. Longer voice notes are rejected with a Hindi prompt asking for a shorter clip.
- **No full udhaar ledger yet:** Unpaid credit sales/purchases are excluded with a Hindi notice. Partial payments record only the explicitly stated received/paid amount.
- **No automated payment/bank verification:** All records, summaries, PDFs, and Mudra drafts are explicitly marked **self-reported, not verified**.
- **Short-horizon insights:** Seasonality cannot be inferred from short histories (e.g., 6 weeks of synthetic data).
- **PDF rendering dependency:** `build_passport()` uses local headless Microsoft Edge / Chromium (`--print-to-pdf`). If unavailable on a server, WhatsApp replies cleanly without crashing.
- **Generated files cleanup:** Member B stores generated PDFs/drafts under `data/generated/`. Avoid committing files in `data/generated/`, and ensure users can trigger `delete my data` to remove them.
- **Single-process per-user lock:** `get_user_lock()` serializes messages per user inside one FastAPI worker process (use one worker with SQLite).
- **WhatsApp dedup table:** `processed_whatsapp_messages` stores only `message_id` and timestamp (no `user_id`), so it is retained across per-user deletion.

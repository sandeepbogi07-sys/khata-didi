# Privacy & Data Handling

> **Status:** Initial guidelines — detailed retention policies and consent flows will be refined as features are built.

## Guiding Principles

1. **No secrets or personal data in Git**
   - Real API keys, webhook tokens, database files, and audio recordings must never be committed.
   - Local environment variables belong in `.env` (gitignored); only placeholder values belong in `.env.example`.

2. **Minimal retention for voice recordings**
   - Incoming WhatsApp/Telegram voice notes should be processed temporarily for transcription and deleted after processing unless the user explicitly opts in to retention.

3. **Explicit user confirmation**
   - Extracted ledger entries must be confirmed by the user before being committed to the ledger or included in a Business Passport PDF or Mudra loan draft.

4. **Synthetic sample data only in the repo**
   - Files committed under `data/synthetic/` must be clearly labelled fake/synthetic data — never real customer names, phone numbers, Aadhaar/PAN numbers, or bank details.

5. **Traceable scheme sources**
   - Documents under `data/schemes/` should contain official public scheme details paired with their source URLs so users can verify every recommendation.

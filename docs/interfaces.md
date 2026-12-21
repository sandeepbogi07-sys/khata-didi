# Member B ↔ Member A Interfaces

> **Status:** Implemented (Phases 0–7 complete on branch `member-b`). All 6 functions perform deterministic Python-only logic, validate `user_id`, reject `aadhaar`/`pan` keys, and filter strictly by `user_id`.

All functions are owned by **Member B**, perform **deterministic Python-only logic** (no LLM arithmetic or eligibility decisions), and **always filter by `user_id`**.

## Rules & Guarantees

- **Shared ledger format (unchanged):** `user_id`, `date` (`YYYY-MM-DD`, IST), `type` (`"sale"` | `"expense"`), `item`, `quantity` (optional), `amount_inr` (number).
- **SQLite mapping on `main`:** Stored in `ledger_entries` (`user_id`, `entry_date`, `type`, `item`, `quantity`, `amount_paise`, `created_at`). Member B also coordinates with `pending_drafts` and Member A's `user_consents` table (on `origin/member-a`).
- **Self-reported disclaimer:** Every generated summary, PDF, scheme result, loan draft, and insight explicitly states that records are self-reported and not independently verified.
- **Eligibility wording:** Always say **"may be eligible"**; never promise loan or scheme approval.
- **Privacy & PII:** Never collect or store Aadhaar or PAN. Never log personal data, raw messages, or secrets. In WhatsApp mode, `user_id` is already HMAC-hashed by Member A.
- **No overwriting Member A files:** `data/synthetic/eval_expected_template.csv` (on `origin/member-a`) belongs to Member A. Member B's synthetic data will use distinct filenames.

## Coordination Notes for Member A

Read-only inspection of `origin/member-a` (`e2707d3`) found:

| Table | Owner | Keyed by `user_id`? | Handled by `delete_user_data`? |
| --- | --- | --- | --- |
| `ledger_entries` | Shared (`app/ledger/db.py`) | Yes | Yes |
| `pending_drafts` | Shared (`app/ledger/db.py`) | Yes | Yes |
| `user_consents` | Member A (`app/extraction/consent.py`) | Yes | Yes (if table exists) |
| `processed_whatsapp_messages` | Member A (`app/channels/dedup.py`) | **No** (`message_id`, `processed_at` only) | No — reported in `note` |

> **Open question for Member A:** If `origin/member-a`'s `payment_status` / `received_or_paid_amount_inr` fields are later added to `ledger_entries`, let Member B know before merging so calculations can handle unpaid/partial `udhaar` consistently.

## Quick Import Reference

```python
from app.passport import (
    build_passport,
    delete_user_data,
    get_summary,
    weekly_insight,
)
from app.schemes import match_schemes
from app.applications import draft_loan
```

All functions accept `user_id` as their first positional argument and optional keyword-only arguments (such as `db_path`, defaulting to `DATABASE_URL` from `app.config.load_settings()` when implemented).

---

## 1. `get_summary`

**Import:** `from app.passport import get_summary` (module: `app/passport/summary.py`)  
**Phase:** 2

### Signature

```python
def get_summary(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict[str, Any]:
```

### Inputs

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `user_id` | `str` | Yes | Non-empty user identifier (HMAC-hashed on WhatsApp). |
| `db_path` | `str \| Path \| None` | No | Optional SQLite path override (defaults to `DATABASE_URL`). |
| `start_date` | `date \| None` | No | Inclusive start date filter (IST). |
| `end_date` | `date \| None` | No | Inclusive end date filter (IST). |

### Return Value (`dict`)

```json
{
  "user_id": "string",
  "period_start": "YYYY-MM-DD or null",
  "period_end": "YYYY-MM-DD or null",
  "days_recorded": 0,
  "entry_count": 0,
  "total_sales_inr": 0,
  "total_expenses_inr": 0,
  "net_profit_inr": 0,
  "monthly_totals": [
    {
      "month": "YYYY-MM",
      "total_sales_inr": 0,
      "total_expenses_inr": 0,
      "net_profit_inr": 0,
      "days_recorded": 0,
      "entry_count": 0
    }
  ],
  "best_sellers": [
    {
      "item": "string",
      "quantity_sold": null,
      "revenue_inr": 0,
      "entry_count": 0,
      "estimated_cost_inr": null,
      "estimated_margin_inr": null,
      "margin_note": "Unknown (item cost not recorded)"
    }
  ],
  "weekday_patterns": [
    {
      "weekday": "Monday",
      "sales_inr": 0,
      "expenses_inr": 0,
      "net_inr": 0,
      "days_recorded": 0
    }
  ],
  "seasonality_note": "Seasonality cannot be determined from short periods such as 6 weeks of data.",
  "data_status": "self-reported, not verified",
  "insufficient_data": true,
  "missing_info": []
}
```

### Errors

- `ValueError`: empty/whitespace/non-string `user_id`, or `start_date > end_date`.
- `ValueError`: unsupported non-`sqlite:///` `DATABASE_URL`.
- `NotImplementedError`: until Phase 2 is implemented.

---

## 2. `build_passport`

**Import:** `from app.passport import build_passport` (module: `app/passport/builder.py`)  
**Phase:** 3

### Signature

```python
def build_passport(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    business_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
```

### Inputs

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `user_id` | `str` | Yes | Non-empty user identifier. |
| `db_path` | `str \| Path \| None` | No | Optional SQLite path override. |
| `output_dir` | `str \| Path \| None` | No | Directory where the generated 1-page PDF is saved. |
| `business_profile` | `dict \| None` | No | Optional non-sensitive business metadata (e.g., `business_name`, `business_type`, `city_or_district`). Must **not** contain `aadhaar` or `pan`. |

### Return Value (`dict`)

```json
{
  "user_id": "string",
  "pdf_path": "path/to/business_passport_<safe_id>.pdf",
  "period_start": "YYYY-MM-DD or null",
  "period_end": "YYYY-MM-DD or null",
  "days_recorded": 0,
  "page_count": 1,
  "disclaimer": "Self-reported records, not independently verified.",
  "missing_fields": [],
  "summary": {}
}
```

### Errors

- `ValueError`: invalid `user_id`, or forbidden PII keys (`aadhaar`, `pan`) in `business_profile`.
- `RuntimeError`: required Devanagari font or PDF dependency unavailable (logged cleanly without leaking user data).
- `NotImplementedError`: until Phase 3 is implemented.

---

## 3. `match_schemes`

**Import:** `from app.schemes import match_schemes` (module: `app/schemes/matcher.py`)  
**Phase:** 4

### Signature

```python
def match_schemes(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
```

### Inputs

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `user_id` | `str` | Yes | Non-empty user identifier. |
| `db_path` | `str \| Path \| None` | No | Optional SQLite path override. |
| `profile` | `dict \| None` | No | Optional facts such as `business_type`, `is_food_business`, `state`, `is_registered_udyam`, `has_fssai`, `annual_turnover_inr`, `requested_loan_inr`. Must **not** contain `aadhaar` or `pan`. |

### Return Value (`dict`)

```json
{
  "user_id": "string",
  "disclaimer": "Self-reported records, not verified. Rules indicate whether you may be eligible; approval is never guaranteed.",
  "matches": [
    {
      "scheme_id": "mudra",
      "name": "Pradhan Mantri Mudra Yojana (PMMY)",
      "category": "scheme",
      "status": "may_be_eligible",
      "reason": "Written rule explanation in plain language.",
      "missing_details": ["business_type"],
      "official_source_url": "https://...",
      "date_checked": "YYYY-MM-DD",
      "citation": "Document section or quote reference"
    }
  ],
  "questions_for_user": ["What type of business do you run?"],
  "self_reported": true
}
```

Valid `status` values: `"may_be_eligible"`, `"not_eligible"`, `"needs_more_info"`.  
Valid `category` values: `"scheme"`, `"registration"`.

### Errors

- `ValueError`: invalid `user_id`, or forbidden PII keys (`aadhaar`, `pan`) in `profile`.
- `FileNotFoundError`: official scheme source documents missing from `data/schemes/`.
- `NotImplementedError`: until Phase 4 is implemented.

---

## 4. `draft_loan`

**Import:** `from app.applications import draft_loan` (module: `app/applications/mudra.py`)  
**Phase:** 5

### Signature

```python
def draft_loan(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    profile: dict[str, Any] | None = None,
    requested_amount_inr: int | float | None = None,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
```

### Inputs

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `user_id` | `str` | Yes | Non-empty user identifier. |
| `db_path` | `str \| Path \| None` | No | Optional SQLite path override. |
| `profile` | `dict \| None` | No | Optional non-sensitive applicant/business fields. Must **not** contain `aadhaar` or `pan`. |
| `requested_amount_inr` | `int \| float \| None` | No | Desired loan amount in INR (must be `> 0` if provided). |
| `output_dir` | `str \| Path \| None` | No | Optional directory to save the draft file. |

### Return Value (`dict`)

```json
{
  "user_id": "string",
  "loan_type": "PMMY Mudra (draft)",
  "category": null,
  "fields": {
    "applicant_name": null,
    "business_name": null,
    "business_type": null,
    "period_start": "YYYY-MM-DD or null",
    "period_end": "YYYY-MM-DD or null",
    "days_recorded": 0,
    "reported_sales_inr": 0,
    "reported_expenses_inr": 0,
    "reported_net_inr": 0,
    "requested_amount_inr": null
  },
  "missing_fields": [],
  "required_documents": [],
  "output_path": null,
  "official_source_url": "https://...",
  "date_checked": "YYYY-MM-DD",
  "disclaimer": "Draft based on self-reported, unverified records. Not an official submission or loan approval guarantee."
}
```

### Errors

- `ValueError`: invalid `user_id`, non-positive `requested_amount_inr`, or forbidden PII keys (`aadhaar`, `pan`) in `profile`.
- `NotImplementedError`: until Phase 5 is implemented.

---

## 5. `weekly_insight`

**Import:** `from app.passport import weekly_insight` (module: `app/passport/insights.py`)  
**Phase:** 6

### Signature

```python
def weekly_insight(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    reference_date: date | None = None,
) -> dict[str, Any]:
```

### Inputs

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `user_id` | `str` | Yes | Non-empty user identifier. |
| `db_path` | `str \| Path \| None` | No | Optional SQLite path override. |
| `reference_date` | `date \| None` | No | IST anchor date for the 7-day window (defaults to `today_ist()`). |

### Return Value (`dict`)

```json
{
  "user_id": "string",
  "language": "hi",
  "has_insight": false,
  "message_hi": "string",
  "period_start": "YYYY-MM-DD or null",
  "period_end": "YYYY-MM-DD or null",
  "days_recorded": 0,
  "metric_basis": null,
  "disclaimer": "Self-reported records, not verified."
}
```

When data is insufficient, `has_insight` is `false`, `metric_basis` is `null`, and `message_hi` states in simple Hindi that more entries are needed — **no invented advice**.

### Errors

- `ValueError`: invalid `user_id`.
- `NotImplementedError`: until Phase 6 is implemented.

---

## 6. `delete_user_data`

**Import:** `from app.passport import delete_user_data` (module: `app/passport/privacy.py`)  
**Phase:** 7

### Signature

```python
def delete_user_data(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
```

### Inputs

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `user_id` | `str` | Yes | Non-empty user identifier whose records and generated files must be deleted. |
| `db_path` | `str \| Path \| None` | No | Optional SQLite path override. |
| `output_dir` | `str \| Path \| None` | No | Optional directory containing generated passports/drafts scoped to `user_id`. |

### Return Value (`dict`)

```json
{
  "user_id": "string",
  "deleted_ledger_entries": 0,
  "deleted_drafts": 0,
  "deleted_consents": 0,
  "deleted_files": [],
  "tables_checked": ["ledger_entries", "pending_drafts", "user_consents"],
  "tables_not_present": [],
  "note": "processed_whatsapp_messages stores message_id only (no user_id column)."
}
```

### Errors

- `ValueError`: invalid `user_id`.
- `NotImplementedError`: until Phase 7 is implemented.

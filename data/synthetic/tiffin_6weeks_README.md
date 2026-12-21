# Synthetic 6-Week Tiffin Business Data (Member B)

> **SYNTHETIC / FAKE DATA ONLY.** This dataset does **not** represent any real person, customer, phone number, or business. It is used solely for testing calculations, PDF generation, scheme matching, loan drafts, and weekly insights.

- **File:** `data/synthetic/tiffin_6weeks_synthetic.csv`
- **User ID:** `synthetic-tiffin-didi-001`
- **Period covered:** `2026-11-09` (Monday) to `2026-12-19` (Saturday) — 6 weeks (Sundays closed, 34 recorded days across 41 calendar days from first to last entry; 2 weekday holidays skipped)
- **Schema (matches shared ledger format):** `user_id,date,type,item,quantity,amount_inr`
- **Business profile:** Fictional home-based vegetarian tiffin service operating primarily Monday–Saturday (Sundays mostly closed, with occasional skipped/holiday days so `days_recorded < 42`).
- **Optional unit-cost assumptions:** `data/synthetic/tiffin_6weeks_item_costs.json` provides **clearly labelled synthetic estimates** for testing optional margin estimates. By default, `get_summary()` leaves margins blank unless unit costs are explicitly supplied.
- **Privacy:** Contains no real names, phone numbers, Aadhaar, PAN, or bank details.
- **Note for Member A:** `data/synthetic/eval_expected_template.csv` (on branch `member-a`) is untouched and separate.

## Loading Repeatably

```python
from app.passport.synthetic_loader import load_synthetic_tiffin_data

result = load_synthetic_tiffin_data("khata_didi.db")
# Running again without reset=True is a safe no-op (no duplicate rows).
```

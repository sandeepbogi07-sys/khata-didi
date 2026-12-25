"""One-page Hindi Business Passport PDF builder (Phase 3)."""

from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from app.config import now_ist
from app.passport._common import (
    DEFAULT_OUTPUT_DIR,
    reject_forbidden_pii,
    resolve_db_path,
    safe_file_stem,
    validate_user_id,
)
from app.passport.summary import get_summary

_BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)

_WEEKDAY_HI = {
    "Monday": "सोमवार",
    "Tuesday": "मंगलवार",
    "Wednesday": "बुधवार",
    "Thursday": "गुरुवार",
    "Friday": "शुक्रवार",
    "Saturday": "शनिवार",
    "Sunday": "रविवार",
}

_DISCLAIMER_TEXT = (
    "स्व-घोषित रिकॉर्ड — स्वतंत्र रूप से सत्यापित नहीं। "
    "Self-reported records, not independently verified."
)


def _find_headless_browser() -> str:
    """Locate an installed Chromium-based browser for accurate Devanagari PDF shaping."""
    env_override = os.environ.get("KHATA_DIDI_PDF_BROWSER", "").strip()
    if env_override and Path(env_override).is_file():
        return env_override

    for candidate in _BROWSER_CANDIDATES:
        if Path(candidate).is_file():
            return candidate

    for cmd in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(cmd)
        if found:
            return found

    raise RuntimeError(
        "No Chromium-based browser (Edge/Chrome) found for Hindi PDF generation. "
        "Set KHATA_DIDI_PDF_BROWSER or install Microsoft Edge/Google Chrome."
    )


def count_pdf_pages(pdf_path: str | Path) -> int:
    """Count PDF page objects without adding external PDF dependencies."""
    data = Path(pdf_path).read_bytes()
    # Match '/Type /Page' not followed by 's' (excludes '/Type /Pages').
    matches = re.findall(rb"/Type\s*/Page(?![a-zA-Z])", data)
    return len(matches)


def _format_inr(amount: int | float) -> str:
    if isinstance(amount, float) and not amount.is_integer():
        return f"₹{amount:,.2f}"
    return f"₹{int(round(amount)):,}"


def render_passport_html(
    summary: dict[str, Any],
    *,
    business_profile: dict[str, Any] | None = None,
    generated_at_str: str | None = None,
) -> str:
    """Build a self-contained one-page A4 HTML document with Devanagari fonts."""
    profile = business_profile or {}
    biz_name = str(profile.get("business_name") or "").strip() or "दर्ज नहीं / Not provided"
    biz_type = str(profile.get("business_type") or "").strip() or "दर्ज नहीं / Not provided"
    location = str(profile.get("city_or_district") or "").strip() or "दर्ज नहीं / Not provided"

    period_start = summary.get("period_start") or "—"
    period_end = summary.get("period_end") or "—"
    days_recorded = int(summary.get("days_recorded") or 0)
    calendar_span = int(summary.get("calendar_span_days") or 0)
    entry_count = int(summary.get("entry_count") or 0)
    generated_label = generated_at_str or now_ist().strftime("%Y-%m-%d %H:%M IST")

    # Monthly rows (limit display neatly to keep one page)
    monthly_rows = summary.get("monthly_totals") or []
    if monthly_rows:
        monthly_html = "".join(
            f"<tr>"
            f"<td>{html.escape(str(row['month']))}</td>"
            f"<td class='num'>{row['days_recorded']}</td>"
            f"<td class='num'>{_format_inr(row['total_sales_inr'])}</td>"
            f"<td class='num'>{_format_inr(row['total_expenses_inr'])}</td>"
            f"<td class='num strong'>{_format_inr(row['net_profit_inr'])}</td>"
            f"</tr>"
            for row in monthly_rows[:6]
        )
    else:
        monthly_html = "<tr><td colspan='5' class='muted'>कोई डेटा दर्ज नहीं / No entries recorded</td></tr>"

    # Best sellers (top 5)
    best_sellers = summary.get("best_sellers") or []
    if best_sellers:
        best_html = "".join(
            f"<tr>"
            f"<td>{html.escape(str(item['item']))}</td>"
            f"<td class='num'>{item['quantity_sold'] if item['quantity_sold'] is not None else '—'}</td>"
            f"<td class='num'>{_format_inr(item['revenue_inr'])}</td>"
            f"<td class='note'>{html.escape(str(item['estimated_margin_inr']) + ' (अनुमानित)' if item['estimated_margin_inr'] is not None else 'लागत दर्ज नहीं')}</td>"
            f"</tr>"
            for item in best_sellers[:5]
        )
    else:
        best_html = "<tr><td colspan='4' class='muted'>कोई बिक्री दर्ज नहीं / No sales recorded</td></tr>"

    # Weekday bar rows
    weekdays = summary.get("weekday_patterns") or []
    max_wd_sales = max((float(w.get("sales_inr") or 0) for w in weekdays), default=0.0)
    weekday_html = ""
    for wd in weekdays:
        val = float(wd.get("sales_inr") or 0)
        pct = int(round((val / max_wd_sales) * 100)) if max_wd_sales > 0 else 0
        label_hi = _WEEKDAY_HI.get(str(wd["weekday"]), str(wd["weekday"]))
        weekday_html += (
            f"<div class='bar-row'>"
            f"<span class='bar-label'>{html.escape(label_hi)} ({html.escape(str(wd['weekday'])[:3])})</span>"
            f"<div class='bar-track'><div class='bar-fill' style='width:{pct}%'></div></div>"
            f"<span class='bar-val'>{_format_inr(wd['sales_inr'])} <small>({wd['days_recorded']}d)</small></span>"
            f"</div>"
        )

    seasonality_hi = (
        "छोटे रिकॉर्ड (जैसे 6 सप्ताह) से मौसमी उतार-चढ़ाव नहीं बताया जा सकता; इसके लिए कम से कम 12 महीने का डेटा आवश्यक है।"
        if calendar_span < 365
        else "अवधि 12+ महीने की है, फिर भी सभी आंकड़े स्व-घोषित और असत्यापित हैं।"
    )

    return f"""<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="utf-8">
<title>Khata Didi — व्यवसाय पासपोर्ट / Business Passport</title>
<style>
  @page {{ size: A4; margin: 11mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: "Nirmala UI", "Noto Sans Devanagari", "Mangal", "Segoe UI", sans-serif;
    color: #1f2937;
    margin: 0;
    padding: 0;
    font-size: 10.5pt;
    line-height: 1.35;
  }}
  .header {{
    border-bottom: 3px solid #0f766e;
    padding-bottom: 8px;
    margin-bottom: 10px;
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
  }}
  .brand {{
    font-size: 19pt;
    font-weight: 700;
    color: #0f766e;
    margin: 0;
  }}
  .subtitle {{
    font-size: 10.5pt;
    color: #374151;
    margin: 2px 0 0 0;
  }}
  .meta-right {{
    text-align: right;
    font-size: 8.5pt;
    color: #4b5563;
  }}
  .disclaimer {{
    background: #fef3c7;
    border: 1px solid #f59e0b;
    border-left: 4px solid #d97706;
    color: #78350f;
    padding: 6px 10px;
    border-radius: 4px;
    font-size: 9pt;
    font-weight: 600;
    margin-bottom: 10px;
  }}
  .profile-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr 1fr;
    gap: 8px;
    background: #f3f4f6;
    padding: 8px 10px;
    border-radius: 5px;
    margin-bottom: 10px;
    font-size: 9pt;
  }}
  .profile-item .lbl {{ color: #6b7280; font-size: 8pt; display: block; }}
  .profile-item .val {{ font-weight: 600; color: #111827; }}
  .kpi-row {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 8px;
    margin-bottom: 12px;
  }}
  .kpi {{
    border: 1px solid #d1d5db;
    border-top: 3px solid #0f766e;
    border-radius: 5px;
    padding: 7px 9px;
    background: #ffffff;
  }}
  .kpi.exp {{ border-top-color: #b45309; }}
  .kpi.net {{ border-top-color: #047857; }}
  .kpi.days {{ border-top-color: #2563eb; }}
  .kpi .k-lbl {{ font-size: 8.2pt; color: #4b5563; }}
  .kpi .k-val {{ font-size: 14pt; font-weight: 700; color: #111827; margin-top: 2px; }}
  .kpi .k-sub {{ font-size: 7.5pt; color: #6b7280; }}
  h2 {{
    font-size: 10.5pt;
    color: #0f766e;
    border-bottom: 1px solid #e5e7eb;
    padding-bottom: 3px;
    margin: 9px 0 5px 0;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 9pt;
    margin-bottom: 6px;
  }}
  th {{
    background: #ecfdf5;
    color: #065f46;
    text-align: left;
    padding: 4px 6px;
    border-bottom: 1px solid #a7f3d0;
    font-weight: 700;
  }}
  td {{
    padding: 4px 6px;
    border-bottom: 1px solid #e5e7eb;
  }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .strong {{ font-weight: 700; }}
  .note {{ font-size: 8pt; color: #4b5563; }}
  .muted {{ text-align: center; color: #6b7280; font-style: italic; }}
  .two-col {{
    display: grid;
    grid-template-columns: 1.15fr 1fr;
    gap: 12px;
  }}
  .bar-row {{
    display: grid;
    grid-template-columns: 105px 1fr 82px;
    align-items: center;
    gap: 6px;
    font-size: 8.2pt;
    margin-bottom: 3px;
  }}
  .bar-track {{
    background: #e5e7eb;
    height: 9px;
    border-radius: 4px;
    overflow: hidden;
  }}
  .bar-fill {{
    background: #0f766e;
    height: 100%;
  }}
  .bar-val {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .callout {{
    background: #f0f9ff;
    border: 1px solid #bae6fd;
    padding: 6px 9px;
    border-radius: 4px;
    font-size: 8.4pt;
    color: #0c4a6e;
    margin-top: 8px;
  }}
  .footer {{
    margin-top: 10px;
    border-top: 1px solid #d1d5db;
    padding-top: 5px;
    font-size: 7.8pt;
    color: #6b7280;
    display: flex;
    justify-content: space-between;
  }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <p class="brand">खाता दीदी — व्यवसाय पासपोर्ट</p>
      <p class="subtitle">Khata Didi · One-Page Business Passport</p>
    </div>
    <div class="meta-right">
      <div><strong>अवधि / Period:</strong> {html.escape(str(period_start))} → {html.escape(str(period_end))}</div>
      <div><strong>दर्ज दिन / Days Recorded:</strong> {days_recorded} दिन (कुल {calendar_span} दिन की अवधि)</div>
      <div><strong>निर्मित / Generated:</strong> {html.escape(generated_label)}</div>
    </div>
  </div>

  <div class="disclaimer">
    ⚠ {html.escape(_DISCLAIMER_TEXT)} आधार या पैन संख्या इस दस्तावेज़ में संग्रहित नहीं की जाती।
  </div>

  <div class="profile-grid">
    <div class="profile-item"><span class="lbl">व्यवसाय का नाम / Business Name</span><span class="val">{html.escape(biz_name)}</span></div>
    <div class="profile-item"><span class="lbl">व्यवसाय प्रकार / Business Type</span><span class="val">{html.escape(biz_type)}</span></div>
    <div class="profile-item"><span class="lbl">शहर / ज़िला / Location</span><span class="val">{html.escape(location)}</span></div>
  </div>

  <div class="kpi-row">
    <div class="kpi">
      <div class="k-lbl">कुल बिक्री / Total Sales</div>
      <div class="k-val">{_format_inr(summary['total_sales_inr'])}</div>
      <div class="k-sub">{entry_count} कुल प्रविष्टियाँ</div>
    </div>
    <div class="kpi exp">
      <div class="k-lbl">कुल खर्च / Total Expenses</div>
      <div class="k-val">{_format_inr(summary['total_expenses_inr'])}</div>
      <div class="k-sub">स्व-घोषित खर्च</div>
    </div>
    <div class="kpi net">
      <div class="k-lbl">शुद्ध बचत / Net Profit</div>
      <div class="k-val">{_format_inr(summary['net_profit_inr'])}</div>
      <div class="k-sub">बिक्री − खर्च (Python गणना)</div>
    </div>
    <div class="kpi days">
      <div class="k-lbl">दर्ज दिन / Days Recorded</div>
      <div class="k-val">{days_recorded}</div>
      <div class="k-sub">{html.escape(str(period_start))} – {html.escape(str(period_end))}</div>
    </div>
  </div>

  <h2>1. महीने का हिसाब / Monthly Summary</h2>
  <table>
    <thead>
      <tr>
        <th>महीना / Month</th>
        <th class="num">दिन / Days</th>
        <th class="num">बिक्री / Sales</th>
        <th class="num">खर्च / Expenses</th>
        <th class="num">शुद्ध / Net</th>
      </tr>
    </thead>
    <tbody>{monthly_html}</tbody>
  </table>

  <div class="two-col">
    <div>
      <h2>2. सबसे ज़्यादा बिक्री / Best Sellers</h2>
      <table>
        <thead>
          <tr>
            <th>आइटम / Item</th>
            <th class="num">संख्या / Qty</th>
            <th class="num">बिक्री / Revenue</th>
            <th>अनुमानित मार्जिन</th>
          </tr>
        </thead>
        <tbody>{best_html}</tbody>
      </table>
    </div>
    <div>
      <h2>3. सप्ताह के दिन / Weekday Pattern</h2>
      {weekday_html}
    </div>
  </div>

  <div class="callout">
    <strong>मौसमी पैटर्न नोट / Seasonality Note:</strong> {html.escape(seasonality_hi)}<br>
    <em>{html.escape(str(summary.get('seasonality_note') or ''))}</em>
  </div>

  <div class="footer">
    <span><strong>नोट:</strong> सभी आंकड़े Python कोड से गणना किए गए हैं, LLM द्वारा नहीं। यह बैंक ऋण स्वीकृति की गारंटी नहीं है।</span>
    <span>No Aadhaar/PAN stored · Self-reported</span>
  </div>
</body>
</html>
"""


def _pdf_looks_complete(pdf_path: Path) -> bool:
    """Return True if pdf_path exists, is non-empty, and ends with a PDF %%EOF marker."""
    if not pdf_path.is_file():
        return False
    size = pdf_path.stat().st_size
    if size <= 0:
        return False
    try:
        with pdf_path.open("rb") as handle:
            handle.seek(max(0, size - 1024))
            tail = handle.read()
    except OSError:
        return False
    return b"%%EOF" in tail


def _run_headless_pdf(browser: str, pdf_path: Path, file_uri: str, timeout: float = 45.0) -> None:
    """Render file_uri to pdf_path, handling Edge processes that linger after writing %%EOF."""
    with tempfile.TemporaryDirectory(
        prefix="khata_didi_edge_", ignore_cleanup_errors=True
    ) as user_data_dir:
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-extensions",
            "--no-pdf-header-footer",
            "--virtual-time-budget=2000",
            f"--user-data-dir={user_data_dir}",
            f"--print-to-pdf={pdf_path.resolve()}",
            file_uri,
        ]
        # Avoid capture_output=True on Windows and poll for a flushed PDF because
        # headless Edge writes %%EOF quickly but can linger open instead of exiting.
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + timeout
        last_size = -1
        stable_checks = 0
        pdf_ready = False

        try:
            while time.monotonic() < deadline:
                rc = proc.poll()
                if rc is not None:
                    if rc == 0 and _pdf_looks_complete(pdf_path):
                        pdf_ready = True
                    break

                if _pdf_looks_complete(pdf_path):
                    cur_size = pdf_path.stat().st_size
                    if cur_size == last_size:
                        stable_checks += 1
                    else:
                        last_size = cur_size
                        stable_checks = 1
                    if stable_checks >= 3:
                        pdf_ready = True
                        try:
                            proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            pass
                        break

                time.sleep(0.2)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5.0)

        if not pdf_ready or not _pdf_looks_complete(pdf_path):
            raise RuntimeError(f"PDF generation failed (exit={proc.poll()})")


def build_passport(
    user_id: str,
    *,
    db_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    business_profile: dict[str, Any] | None = None,
    item_unit_costs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a one-page Hindi Business Passport PDF for user_id.

    See docs/interfaces.md for the full input/output/error contract.
    """
    cleaned_user_id = validate_user_id(user_id)
    reject_forbidden_pii(business_profile)

    target_db = resolve_db_path(db_path)
    summary = get_summary(cleaned_user_id, db_path=target_db, item_unit_costs=item_unit_costs)

    out_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_file_stem(cleaned_user_id)
    pdf_path = out_dir / f"business_passport_{stem}.pdf"

    profile = business_profile or {}
    missing_fields = [
        key
        for key in ("business_name", "business_type", "city_or_district")
        if not str(profile.get(key) or "").strip()
    ]
    missing_fields.extend(summary.get("missing_info") or [])

    html_content = render_passport_html(summary, business_profile=profile)
    browser = _find_headless_browser()

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".html", encoding="utf-8", delete=False
    ) as tmp_html:
        tmp_html.write(html_content)
        tmp_html_path = Path(tmp_html.name)

    try:
        if pdf_path.exists():
            pdf_path.unlink()
        file_uri = tmp_html_path.resolve().as_uri()
        _run_headless_pdf(browser, pdf_path, file_uri, timeout=45.0)
    finally:
        tmp_html_path.unlink(missing_ok=True)

    page_count = count_pdf_pages(pdf_path)

    return {
        "user_id": cleaned_user_id,
        "pdf_path": str(pdf_path.resolve()),
        "period_start": summary["period_start"],
        "period_end": summary["period_end"],
        "days_recorded": summary["days_recorded"],
        "page_count": page_count,
        "disclaimer": _DISCLAIMER_TEXT,
        "missing_fields": missing_fields,
        "summary": summary,
    }

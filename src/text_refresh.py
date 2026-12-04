"""Keep decision_text.parquet in step with the two decision tables, inside the daily refresh.

Before this, refresh.py added rows to the two tables and never touched decision_text, so every decision
added after the 2026-11-16 build had no text row (74 FLRA 680, 74 FLRA 668, 2026 FSIP 006 on 2026-12-04).

needs_text(...) picks the rows to (re)fetch: no text row at all, or a row whose status says the fetch
did not finish. build_row(...) fetches the decision's page (and its PDF when the page has no body), applies the
same rules as src/build_text.py (a PDF with no text layer is OCR'd, src/ocr.py, status ok_ocr), and always returns a row with a text_status; a failure is a status
("fetch_error" for a timeout, 5xx, refusal or unreadable PDF; "http_error" for 404/410), with the reason in
text_note, never an exception and never a skipped row. update_text(...) does this for a capped number of rows
per run and returns the new text table. The PDF goes to a temp directory that is deleted at once.

For FSIP rows the page is also where `parties` comes from (src/fsip_parties.py); build_row returns it.
"""
import os, subprocess, sys, tempfile, time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ocr
import text as textmod
from build_text import PAGE_INCOMPLETE, PAGE_WRONG_DECISION, case_check
from fsip_parties import parties_from_page

UA = "decision-text-mirror"
PAUSE = 2.0  # seconds between requests to flra.gov
# Most rows to fetch in one run (about 2 requests each at PAUSE s). More than this is left for the next
# run; the health check (src/health.py) fails if any decision from the last 14 days is still without text.
MAX_ROWS_PER_RUN = 60
# One run must fit the workflow's 45-minute job timeout (refresh.yml). OCR takes about 50 s per scanned PDF, so
# a run OCRs at most MAX_OCR_PER_RUN PDFs and starts no new row after TIME_BUDGET_S seconds; whatever is left is
# picked up by the next run (a logged line says how many). Both can be raised for a run on the Mac, which has no
# job timeout: REFRESH_MAX_OCR, REFRESH_TIME_BUDGET_S.
MAX_OCR_PER_RUN = int(os.environ.get("REFRESH_MAX_OCR", 20))
TIME_BUDGET_S = int(os.environ.get("REFRESH_TIME_BUDGET_S", 20 * 60))
# Statuses that mean "the fetch did not finish": always retried.
RETRY_ALWAYS = {"fetch_error"}
# Statuses that can be permanent (a 404, a title-only page, a scanned PDF) but may also be a page FLRA has
# not filled in yet: retried only while the decision is this young, so old scans are not re-fetched daily.
RETRY_IF_RECENT = {"http_error", "empty", "partial", "wrong_page"}
RECENT_DAYS = 30
TEXT_COLUMNS = ["html_url", "table", "citation", "case_number", "text_status", "text_source", "text_chars",
                "text", "text_note", "text_fetched_at"]


class Fetcher:
    """requests with the mirror's User-Agent and a pause. get(url) -> (status_code or None, bytes, error)."""

    def __init__(self, pause=PAUSE):
        self.pause = pause
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.refused = False  # set on 403/429; the caller stops asking

    def get(self, url):
        time.sleep(self.pause)
        try:
            r = self.s.get(url, timeout=60)
        except requests.RequestException as e:
            return None, b"", f"{type(e).__name__}: {str(e)[:120]}"
        if r.status_code in (403, 429):
            self.refused = True
        return r.status_code, r.content, f"HTTP {r.status_code}" if r.status_code != 200 else ""


def pdftotext_bytes(data):
    """Text of a PDF held in memory; the file lives in a temp directory removed on return."""
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.pdf")
        with open(p, "wb") as fh:
            fh.write(data)
        r = subprocess.run(["pdftotext", "-enc", "UTF-8", p, "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"pdftotext exit {r.returncode}")
    return textmod.normalise(r.stdout.decode("utf-8", "replace").replace("\f", "\n"))


def _row(r, status, source, text, note="", now=None):
    return {"html_url": r["html_url"], "table": r["table"], "citation": r.get("citation"),
            "case_number": r.get("case_number"), "text_status": status, "text_source": source,
            "text_chars": len(text), "text": text, "text_note": note,
            "text_fetched_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")}


def build_row(r, get, now=None):
    """r: dict with html_url, table ('authority'/'fsip'), citation, case_number, pdf_url.
    get(url) -> (status, bytes, error). Returns (text_row, parties) where parties is '' unless table is fsip
    and the page has a title."""
    code, body, err = get(r["html_url"])
    if code in (404, 410):
        return _row(r, "http_error", "none", "", f"page returned {code}", now), ""
    if code != 200:
        return _row(r, "fetch_error", "none", "", f"page: {err}", now), ""
    page = body.decode("utf-8", "replace")
    status, txt, _, _ = textmod.extract(page)
    parties = ""
    if r["table"] == "fsip":
        parties = parties_from_page(page, txt)[0]
    bad = r["html_url"] in PAGE_WRONG_DECISION
    if status == "ok" and not bad and r["html_url"] not in PAGE_INCOMPLETE:
        return _row(r, "ok", "html", txt, "", now), parties
    # No usable body: the PDF.
    ptxt, why = "", "no pdf_url"
    pdf = r.get("pdf_url")
    if isinstance(pdf, str) and pdf:
        pcode, pbody, perr = get(pdf)
        if pcode != 200:
            return _row(r, "fetch_error", "none", "", f"pdf: {perr}", now), parties
        try:
            ptxt = pdftotext_bytes(pbody)
        except (OSError, RuntimeError) as e:  # includes pdftotext not installed
            return _row(r, "fetch_error", "none", "", f"pdf unreadable: {e}", now), parties
        why = "" if ptxt else "pdf has no text layer (scan)"
        if not ptxt:  # image scan: OCR it. A failed OCR is a retryable fetch_error, never a wrong status.
            try:
                otxt = ocr.ocr_pdf_bytes(pbody)
            except (OSError, RuntimeError) as e:
                return _row(r, "fetch_error", "none", "", f"ocr failed: {e}", now), parties
            if otxt and bad and case_check(r["table"], r["case_number"], otxt) == "none":
                otxt, why = "", "ocr text lacks the row's case number"
            if otxt:
                return _row(r, "ok_ocr", "ocr", otxt, "OCR of a scanned PDF; may contain recognition errors", now), parties
            why = "pdf is a scan and OCR found no text" if why.startswith("pdf has no text layer") else why
        if ptxt and bad and case_check(r["table"], r["case_number"], ptxt) == "none":
            ptxt, why = "", "pdf text lacks the row's case number"
    if ptxt:
        return _row(r, "ok_pdf", "pdf", ptxt, "", now), parties
    if bad:
        return _row(r, "wrong_page", "none", "", f"page shows another decision; {why}", now), parties
    if status == "ok":
        return _row(r, "partial", "html", txt, f"page is cut off or a pointer; {why}", now), parties
    return _row(r, "empty", "none", "", f"no body on the page; {why}", now), parties


def needs_text(decisions, texts, today=None, recent_days=RECENT_DAYS):
    """decisions: DataFrame with html_url, table, issuance_date. texts: current decision_text table.
    Returns decisions rows to fetch, newest first: no text row, or a retryable status."""
    today = today or date.today()
    cutoff = (today - timedelta(days=recent_days)).isoformat()
    status = dict(zip(texts["html_url"], texts["text_status"]))
    want = []
    for r in decisions.itertuples(index=False):
        st = status.get(r.html_url)
        recent = isinstance(r.issuance_date, str) and r.issuance_date >= cutoff
        if st is None or st in RETRY_ALWAYS or (st in RETRY_IF_RECENT and recent):
            want.append(r._asdict())
    return sorted(want, key=lambda x: x.get("issuance_date") or "", reverse=True)


def used_ocr(row):
    """True if building this row ran (or tried) OCR, so it counts against the per-run OCR cap."""
    return row["text_source"] == "ocr" or "ocr" in (row["text_note"] or "").lower()


def update_text(authority, fsip, texts, fetcher, today=None, max_rows=MAX_ROWS_PER_RUN, log=print,
                max_ocr=None, budget_s=None, clock=time.monotonic):
    """Returns (new_texts, fsip_parties, summary). fsip_parties maps html_url -> parties for FSIP rows
    fetched this run. Stops fetching (without raising) if FLRA refuses; rows not reached keep their old state
    and the health check reports them."""
    dec = pd.concat([authority.assign(table="authority"), fsip.assign(table="fsip", citation=None)],
                    ignore_index=True)[["html_url", "table", "citation", "case_number", "pdf_url", "issuance_date"]]
    todo = needs_text(dec, texts, today)
    summary = {"needed": len(todo), "fetched": 0, "by_status": {}, "left_for_next_run": 0, "refused": False,
               "ocr": 0, "stopped_early": ""}
    max_ocr = MAX_OCR_PER_RUN if max_ocr is None else max_ocr
    budget_s = TIME_BUDGET_S if budget_s is None else budget_s
    start = clock()
    new_rows, parties = [], {}
    for r in todo[:max_rows]:
        if fetcher.refused:
            break
        if summary["ocr"] >= max_ocr:
            summary["stopped_early"] = f"OCR cap of {max_ocr} PDFs reached"
            break
        if clock() - start > budget_s:
            summary["stopped_early"] = f"time budget of {budget_s} s used"
            break
        row, p = build_row(r, fetcher.get)
        summary["ocr"] += used_ocr(row)
        new_rows.append(row)
        if p:
            parties[r["html_url"]] = p
        summary["by_status"][row["text_status"]] = summary["by_status"].get(row["text_status"], 0) + 1
        log(f"text {row['text_status']:<11} {r['html_url']} {row['text_note']}")
    summary["fetched"] = len(new_rows)
    summary["left_for_next_run"] = len(todo) - len(new_rows)
    summary["refused"] = fetcher.refused
    if summary["stopped_early"]:
        log(f"STOPPED EARLY: {summary['stopped_early']}; {summary['left_for_next_run']} of {summary['needed']} "
            f"decisions still need text and are left for the next run")
    if not new_rows:
        return texts, parties, summary
    new = pd.DataFrame(new_rows, columns=TEXT_COLUMNS)
    kept = texts[~texts["html_url"].isin(set(new["html_url"]))]
    out = pd.concat([kept.reindex(columns=TEXT_COLUMNS), new], ignore_index=True)
    return out, parties, summary

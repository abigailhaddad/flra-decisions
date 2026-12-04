"""One-off: OCR the decisions whose PDF is an image scan (text_status empty, or partial with a scanned PDF).

    python src/ocr_backfill.py                 # fetch + OCR, one PDF at a time, resumable
    python src/ocr_backfill.py --limit 3       # trial
    python src/ocr_backfill.py --cache-only    # no network: finish rows left over from a 403/timeout using the PDFs
                                               #   already saved by src/fetch_text.py --pdfs in raw/text_pdf
    python src/ocr_backfill.py --build         # results -> out/decision_text_ocr.parquet (local, not published)
    python src/ocr_backfill.py --merge         # latest PUBLISHED decision_text.parquet + these rows
                                               #   -> out/decision_text_merged.parquet

Which rows: out/decision_text.parquet rows with text_status empty or partial that have a pdf_url in
out/authority_decisions.parquet / out/fsip_decisions.parquet. For each: GET the PDF (one request per second,
User-Agent "decision-text-mirror"), skip it if pdftotext finds a text layer (row left alone), else OCR it
(src/ocr.py: pdftoppm 300 dpi + tesseract, page by page). The PDF and page images are deleted before the next
request. Result per row is appended to raw/ocr_backfill/results.jsonl, so a rerun skips finished rows and
retries failures. Stops on a 403/429.

--merge reads the latest published file from Hugging Face and replaces only the rows OCR'd here (status ok_ocr),
and only where the published row is still empty/partial (so a newer refresh result is never overwritten).
Every other row is byte-for-byte the published one. It refuses to write if the row count or URL set changes.
"""
import json, os, sys
from datetime import datetime, timezone

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ocr
import text_refresh as TR

RESULTS = os.path.join("raw", "ocr_backfill", "results.jsonl")
OCR_NOTE = "OCR of a scanned PDF; may contain recognition errors"
REPLACEABLE = {"empty", "partial"}
REPO = "abigailhaddad/flra-decisions"


def targets(texts, authority, fsip):
    pdf = dict(zip(authority.html_url, authority.pdf_url)) | dict(zip(fsip.html_url, fsip.pdf_url))
    t = texts[texts.text_status.isin(REPLACEABLE)]
    out = []
    for r in t.to_dict("records"):
        u = pdf.get(r["html_url"])
        if isinstance(u, str) and u:
            out.append({**r, "pdf_url": u})
    return out


def process(r, get, now=None):
    """-> result dict {html_url, status, text, note}. status: ok_ocr, has_text_layer, ocr_empty, fetch_error."""
    code, body, err = get(r["pdf_url"])
    res = {"html_url": r["html_url"], "text": "", "note": ""}
    if code != 200:
        return {**res, "status": "fetch_error", "note": f"pdf: {err}"}
    try:
        if TR.pdftotext_bytes(body):
            return {**res, "status": "has_text_layer", "note": "pdftotext found text; row left alone"}
        txt = ocr.ocr_pdf_bytes(body)
    except (OSError, RuntimeError) as e:
        return {**res, "status": "fetch_error", "note": f"ocr: {e}"}
    if not txt:
        return {**res, "status": "ocr_empty", "note": "tesseract found no text"}
    return {**res, "status": "ok_ocr", "text": txt, "note": OCR_NOTE}


def load_results():
    done = {}
    if os.path.exists(RESULTS):
        for ln in open(RESULTS, encoding="utf-8"):
            if ln.strip():
                d = json.loads(ln)
                done[d["html_url"]] = d  # a later line wins
    return done


def apply_results(texts, results, now=None):
    """Replace, in texts, the rows with an ok_ocr result and a still-replaceable status. Returns (df, n_replaced)."""
    now = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    ok = {u: d for u, d in results.items() if d["status"] == "ok_ocr"}
    out = texts.copy()
    m = out.html_url.isin(ok) & out.text_status.isin(REPLACEABLE)
    u = out.loc[m, "html_url"]
    out.loc[m, "text"] = u.map(lambda x: ok[x]["text"])
    out.loc[m, "text_note"] = u.map(lambda x: ok[x]["note"])
    out.loc[m, "text_status"], out.loc[m, "text_source"], out.loc[m, "text_fetched_at"] = "ok_ocr", "ocr", now
    out.loc[m, "text_chars"] = out.loc[m, "text"].str.len()
    out["text_chars"] = out["text_chars"].astype(texts["text_chars"].dtype)
    return out, int(m.sum())


def merge_onto_latest(latest, results):
    """latest: the newest published decision_text DataFrame. Replaces only OCR'd rows; same rows in and out."""
    out, n = apply_results(latest, results)
    assert len(out) == len(latest) and set(out.html_url) == set(latest.html_url) and out.html_url.is_unique
    changed = (out.text_status != latest.text_status) | (out.text != latest.text)
    assert int(changed.sum()) == n and set(out.loc[changed, "text_status"]) <= {"ok_ocr"}
    return out, n


def main():
    a, f = pd.read_parquet("out/authority_decisions.parquet"), pd.read_parquet("out/fsip_decisions.parquet")
    texts = pd.read_parquet("out/decision_text.parquet")
    os.makedirs(os.path.dirname(RESULTS), exist_ok=True)
    if "--build" in sys.argv:
        out, n = apply_results(texts, load_results())
        out.to_parquet("out/decision_text_ocr.parquet", index=False)
        print(f"wrote out/decision_text_ocr.parquet: {n} rows replaced; statuses:\n"
              f"{out.groupby(['table', 'text_status']).size()}")
        return
    if "--merge" in sys.argv:
        from hf_retry import hf_retry
        latest = hf_retry(pd.read_parquet, f"https://huggingface.co/datasets/{REPO}/resolve/main/decision_text.parquet")
        out, n = merge_onto_latest(latest, load_results())
        out.to_parquet("out/decision_text_merged.parquet", index=False)
        print(f"latest published: {len(latest)} rows; replaced {n} with ok_ocr; wrote out/decision_text_merged.parquet")
        print(out.groupby(["table", "text_status"]).size())
        return
    lim = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    if "--cache-only" in sys.argv:
        from fetch_text import PDF_DIR, cache_name

        def cached(url):
            p = os.path.join(PDF_DIR, cache_name(url))
            return (200, open(p, "rb").read(), "") if os.path.exists(p) else (None, b"", "not in raw/text_pdf")
        fetcher = type("C", (), {"refused": False, "get": staticmethod(cached)})
    else:
        fetcher = TR.Fetcher(pause=1.0)
    todo_all = targets(texts, a, f)
    done = load_results()
    todo = [r for r in todo_all if done.get(r["html_url"], {}).get("status") not in ("ok_ocr", "has_text_layer", "ocr_empty")]
    print(f"{len(todo_all)} targets, {len(todo_all) - len(todo)} already done, {len(todo)} to do", flush=True)
    for k, r in enumerate(todo[:lim] if lim else todo, 1):
        if fetcher.refused:
            sys.exit("STOP: FLRA refused (403/429); rerun later to resume")
        res = process(r, fetcher.get)
        with open(RESULTS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(res) + "\n")
        print(f"{k}/{len(todo)} {res['status']:<14} {len(res['text']):>6} chars {r['html_url']} {res['note'] if res['status'] != 'ok_ocr' else ''}", flush=True)


if __name__ == "__main__":
    main()

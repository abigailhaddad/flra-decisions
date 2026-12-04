"""OCR path: a generated image-only PDF through src/ocr.py, text_refresh.build_row, and the backfill merge."""
import io, os, shutil, sys
from datetime import datetime, timezone

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import health as H
import ocr
import ocr_backfill as OB
import text_refresh as TR

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)
HAVE_TOOLS = all(shutil.which(t) or os.path.exists(f"/opt/homebrew/bin/{t}") for t in ("tesseract", "pdftoppm", "pdfinfo"))
needs_tools = pytest.mark.skipif(not HAVE_TOOLS, reason="tesseract/poppler not installed")
SENTENCES = ["The Panel orders the parties to adopt the following wording.",
             "Case number 2026 FSIP 099 was decided on March fourth."]


def scan_pdf(pages=1):
    """An image-only PDF (no text layer): each page is a rendered picture of text."""
    from PIL import Image, ImageDraw, ImageFont
    font = None
    for p in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf"):
        if os.path.exists(p):
            font = ImageFont.truetype(p, 40)
            break
    imgs = []
    for n in range(pages):
        im = Image.new("L", (1700, 800), 255)
        d = ImageDraw.Draw(im)
        for i, s in enumerate(SENTENCES):
            d.text((60, 80 + i * 90), s if n == 0 else f"Page {n + 1}. {s}", fill=0, font=font)
        imgs.append(im)
    b = io.BytesIO()
    imgs[0].save(b, "PDF", resolution=200, save_all=True, append_images=imgs[1:])
    return b.getvalue()


def test_scan_pdf_has_no_text_layer():
    if not shutil.which("pdftotext"):
        pytest.skip("poppler not installed")
    assert TR.pdftotext_bytes(scan_pdf()) == ""


@needs_tools
def test_ocr_reads_every_page_and_leaves_no_files(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    txt = ocr.ocr_pdf_bytes(scan_pdf(pages=2))
    assert "Panel orders the parties" in txt and "Page 2." in txt and "2026 FSIP 099" in txt
    assert list(tmp_path.iterdir()) == []  # PDF and page images deleted


@needs_tools
def test_build_row_scan_becomes_ok_ocr():
    pdf = scan_pdf()
    page = "<html><body><h1>A and B</h1><article class='c-article'></article></body></html>".encode()
    r = dict(html_url="https://www.flra.gov/fsip/x", table="fsip", citation=None, case_number="2026 FSIP 099",
             pdf_url="https://www.flra.gov/p.pdf")
    g = lambda u: (200, pdf if u.endswith(".pdf") else page, "")
    row, _ = TR.build_row(r, g, NOW)
    assert row["text_status"] == "ok_ocr" and row["text_source"] == "ocr"
    assert row["text_chars"] == len(row["text"]) > 50 and "may contain recognition errors" in row["text_note"]


def test_build_row_ocr_failure_is_fetch_error_not_empty(monkeypatch):
    def boom(_):
        raise RuntimeError("tesseract not installed")
    monkeypatch.setattr(TR.ocr, "ocr_pdf_bytes", boom)
    monkeypatch.setattr(TR, "pdftotext_bytes", lambda b: "")
    page = "<html><body><article class='c-article'></article></body></html>".encode()
    r = dict(html_url="https://www.flra.gov/fsip/x", table="fsip", citation=None, case_number="c", pdf_url="https://x/p.pdf")
    row, _ = TR.build_row(r, lambda u: (200, b"%PDF" if u.endswith(".pdf") else page, ""), NOW)
    assert row["text_status"] == "fetch_error" and "ocr failed" in row["text_note"]
    assert "fetch_error" in TR.RETRY_ALWAYS


def test_build_row_blank_ocr_stays_empty(monkeypatch):
    monkeypatch.setattr(TR.ocr, "ocr_pdf_bytes", lambda b: "")
    monkeypatch.setattr(TR, "pdftotext_bytes", lambda b: "")
    page = "<html><body><article class='c-article'></article></body></html>".encode()
    r = dict(html_url="https://www.flra.gov/fsip/x", table="fsip", citation=None, case_number="c", pdf_url="https://x/p.pdf")
    row, _ = TR.build_row(r, lambda u: (200, b"%PDF" if u.endswith(".pdf") else page, ""), NOW)
    assert row["text_status"] == "empty" and "OCR found no text" in row["text_note"]


def test_ok_ocr_is_not_refetched_and_counts_as_text():
    assert "ok_ocr" not in TR.RETRY_ALWAYS | TR.RETRY_IF_RECENT
    assert "ok_ocr" in H.OK_STATUSES
    dec = pd.DataFrame({"html_url": ["u"], "table": ["fsip"], "issuance_date": ["2026-12-01"]})
    texts = pd.DataFrame({"html_url": ["u"], "text_status": ["ok_ocr"]})
    assert TR.needs_text(dec, texts, today=datetime(2026, 12, 4).date()) == []


def texts_df():
    rows = [("a", "empty", ""), ("b", "partial", "cut off"), ("c", "ok", "fine"), ("d", "empty", ""), ("e", "ok_pdf", "pdf")]
    return pd.DataFrame({"html_url": [r[0] for r in rows], "table": "fsip", "citation": None, "case_number": "n",
                         "text_status": [r[1] for r in rows], "text_source": "x", "text_chars": [len(r[2]) for r in rows],
                         "text": [r[2] for r in rows], "text_note": "", "text_fetched_at": "t"})


def test_merge_replaces_only_ocr_rows_and_not_newer_state():
    res = {"a": {"html_url": "a", "status": "ok_ocr", "text": "scanned words", "note": OB.OCR_NOTE},
           "b": {"html_url": "b", "status": "ok_ocr", "text": "whole decision", "note": OB.OCR_NOTE},
           "d": {"html_url": "d", "status": "ocr_empty", "text": "", "note": ""},
           "c": {"html_url": "c", "status": "ok_ocr", "text": "SHOULD NOT APPLY", "note": ""},  # published row is ok
           "z": {"html_url": "z", "status": "ok_ocr", "text": "not in published", "note": ""}}
    latest = texts_df()
    out, n = OB.merge_onto_latest(latest, res)
    assert n == 2 and len(out) == 5 and list(out.html_url) == list(latest.html_url)
    got = out.set_index("html_url")
    assert got.loc["a", "text_status"] == "ok_ocr" and got.loc["a", "text_chars"] == 13 and got.loc["a", "text_source"] == "ocr"
    assert got.loc["b", "text"] == "whole decision"
    for u in "cde":  # untouched
        pd.testing.assert_series_equal(got.loc[u], latest.set_index("html_url").loc[u])


def test_targets_are_empty_or_partial_with_a_pdf():
    a = pd.DataFrame({"html_url": ["a"], "pdf_url": ["https://x/a.pdf"]})
    f = pd.DataFrame({"html_url": ["b", "d"], "pdf_url": ["https://x/b.pdf", None]})
    t = OB.targets(texts_df(), a, f)
    assert [r["html_url"] for r in t] == ["a", "b"]  # d has no pdf; c, e are ok


def test_health_counts_recent_ok_ocr_as_text_but_not_empty():
    from datetime import date
    a = pd.DataFrame({"citation": [], "case_number": [], "issuance_date": [], "parties_or_detail": [], "html_url": []})
    f = pd.DataFrame({"case_number": ["2026 FSIP 006"], "issuance_date": ["2026-12-01"], "parties": ["A and B"], "html_url": ["uf"]})
    ok = H.run_checks(a, f, pd.DataFrame({"html_url": ["uf"], "text_status": ["ok_ocr"]}), date(2026, 12, 4))
    assert all(x["ok"] for x in ok)
    bad = H.run_checks(a, f, pd.DataFrame({"html_url": ["uf"], "text_status": ["empty"]}), date(2026, 12, 4))
    assert not {x["name"]: x for x in bad}["recent_decisions_have_text"]["ok"]

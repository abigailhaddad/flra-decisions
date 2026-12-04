"""Text refresh, FSIP parties, backfill, health check. No network: fetches are fake functions."""
import gzip, os, sys
from datetime import date, datetime, timezone

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import fsip_parties as FP
import text_refresh as TR
import backfill_parties as BP
import health as H
import refresh
from fetch_text import cache_name

BODY = '<article class="c-article"><div class="c-field--name-body"><p>{}</p></div></article>'


def page(title, body="The Panel held that the union's proposal is adopted. " * 3):
    inner = BODY.format(body) if body else "<article class='c-article'></article>"
    return f"<html><head><title>{title}</title></head><body><h1>{title}</h1>{inner}</body></html>"


class Resp:
    """get(url) -> (status, bytes, err) from a dict url -> (status, bytes)."""
    def __init__(self, table):
        self.t, self.calls = table, []

    def __call__(self, url):
        self.calls.append(url)
        code, body = self.t.get(url, (None, b""))
        return code, body, "" if code == 200 else (f"HTTP {code}" if code else "ConnectError: boom")


def rec(**kw):
    d = dict(html_url="https://www.flra.gov/fsip/2026fs_", table="fsip", citation=None,
             case_number="2026 FSIP 006", pdf_url="https://www.flra.gov/p.pdf")
    d.update(kw)
    return d


# ---- parties -----------------------------------------------------------------------------------
def test_parties_from_title_strips_prefix():
    t = "In the Matter of SOCIAL SECURITY ADMINISTRATION and AMERICAN FEDERATION OF GOVERNMENT EMPLOYEES, COUNCIL 220"
    assert FP.parties_from_page(page(t)) == (t[len("In the Matter of "):], "title")


def test_parties_glued_and_is_split_but_never_inside_a_word():
    p, src = FP.parties_from_page(page("OFFICE OF PERSONNEL MANAGEMENTandAMERICAN FEDERATION, ALEXANDRIA, VIRGINIA"))
    assert p == "OFFICE OF PERSONNEL MANAGEMENT and AMERICAN FEDERATION, ALEXANDRIA, VIRGINIA"
    assert src == "title+and_split"
    assert FP.parties_from_page(page("STANDARDS AND ALEXANDRIA"))[1] == "title"


def test_parties_caption_repairs_glued_words_only_when_letters_match():
    title = "DEPARTMENT OF THE INTERIORNATIONAL PARK SERVICEandNATIONAL TREASURY EMPLOYEES UNION"
    text = "United States of America BEFORE THE PANEL In the Matter of DEPARTMENT OF THE INTERIOR NATIONAL PARK SERVICE and NATIONAL TREASURY EMPLOYEES UNION Case No. 10 FSIP 1"
    p, src = FP.parties_from_page(page(title), text)
    assert p == "DEPARTMENT OF THE INTERIOR NATIONAL PARK SERVICE and NATIONAL TREASURY EMPLOYEES UNION"
    assert src == "title+caption"
    other = "In the Matter of SOMETHING ELSE and ANOTHER Case No. 1"
    assert FP.parties_from_page(page(title), other)[1] != "title+caption"


def test_parties_empty_without_title():
    assert FP.parties_from_page("<html><body>x</body></html>") == ("", "none")


# ---- text refresh ------------------------------------------------------------------------------
NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


def test_build_row_ok_from_page_with_parties():
    g = Resp({rec()["html_url"]: (200, page("In the Matter of A and B").encode())})
    row, parties = TR.build_row(rec(), g, NOW)
    assert row["text_status"] == "ok" and row["text_source"] == "html" and "Panel held" in row["text"]
    assert parties == "A and B" and g.calls == [rec()["html_url"]]


def test_build_row_failures_get_a_status_not_an_exception():
    u = rec()["html_url"]
    assert TR.build_row(rec(), Resp({}), NOW)[0]["text_status"] == "fetch_error"          # connection error
    assert TR.build_row(rec(), Resp({u: (503, b"")}), NOW)[0]["text_status"] == "fetch_error"
    assert TR.build_row(rec(), Resp({u: (403, b"")}), NOW)[0]["text_note"] == "page: HTTP 403"
    assert TR.build_row(rec(), Resp({u: (404, b"")}), NOW)[0]["text_status"] == "http_error"
    # page has no body, PDF fetch fails
    g = Resp({u: (200, page("T", body="").encode()), rec()["pdf_url"]: (500, b"")})
    row = TR.build_row(rec(), g, NOW)[0]
    assert row["text_status"] == "fetch_error" and row["text_note"].startswith("pdf:")


def test_build_row_pdf_fallback_empty_scan_and_no_pdf(monkeypatch):
    u, pu = rec()["html_url"], rec()["pdf_url"]
    g = Resp({u: (200, page("T", body="").encode()), pu: (200, b"%PDF")})
    monkeypatch.setattr(TR, "pdftotext_bytes", lambda b: "Decision text from the PDF.")
    row = TR.build_row(rec(), g, NOW)[0]
    assert (row["text_status"], row["text_source"]) == ("ok_pdf", "pdf")
    monkeypatch.setattr(TR.ocr, "ocr_pdf_bytes", lambda b: "")  # OCR itself is tested in test_ocr.py
    monkeypatch.setattr(TR, "pdftotext_bytes", lambda b: "")
    row = TR.build_row(rec(), g, NOW)[0]
    assert row["text_status"] == "empty" and "scan" in row["text_note"]
    row = TR.build_row(rec(pdf_url=None), g, NOW)[0]
    assert row["text_status"] == "empty" and "no pdf_url" in row["text_note"]

    def boom(b):
        raise OSError("pdftotext missing")
    monkeypatch.setattr(TR, "pdftotext_bytes", boom)
    assert TR.build_row(rec(), g, NOW)[0]["text_status"] == "fetch_error"


def decisions():
    return pd.DataFrame({"html_url": ["u1", "u2", "u3", "u4", "u5"], "table": "authority",
                         "issuance_date": ["2026-11-20", "2026-11-25", "2026-01-01", "2026-11-26", "2026-11-27"]})


def texts(rows):
    return pd.DataFrame(rows, columns=["html_url", "text_status"])


def test_needs_text_missing_failed_and_recent_retries():
    t = texts([("u2", "ok"), ("u3", "empty"), ("u4", "empty"), ("u5", "fetch_error")])
    got = [r["html_url"] for r in TR.needs_text(decisions(), t, today=date(2026, 12, 4))]
    # u1 no row; u4 recent empty; u5 fetch_error; u3 is an old empty (not retried); u2 ok
    assert got == ["u5", "u4", "u1"]
    assert [r["html_url"] for r in TR.needs_text(decisions(), texts([("u5", "fetch_error")]),
                                                 today=date(2027, 6, 1))].count("u5") == 1  # always retried


def test_update_text_adds_rows_fills_parties_and_stops_on_refusal():
    a = pd.DataFrame({"html_url": ["https://x/a1"], "citation": ["74 FLRA 680"], "case_number": ["0-AR-1"],
                      "pdf_url": [None], "issuance_date": ["2026-11-20"]})
    f = pd.DataFrame({"html_url": ["https://x/f1", "https://x/f2"], "case_number": ["2026 FSIP 006", "2026 FSIP 007"],
                      "pdf_url": [None, None], "issuance_date": ["2026-11-25", "2026-11-24"]})
    old = pd.DataFrame({"html_url": ["https://x/old"], "table": ["authority"], "citation": ["1 FLRA 1"],
                        "case_number": ["c"], "text_status": ["ok"], "text_source": ["html"], "text_chars": [3],
                        "text": ["abc"]})

    class F:
        refused = False
        calls = 0

        def get(self, url):
            F.calls += 1
            if url.endswith("f2"):
                self.refused = True
                return 403, b"", "HTTP 403"
            return 200, page("In the Matter of P and Q" if "f1" in url else "Z").encode(), ""

    new, parties, s = TR.update_text(a, f, old, F(), today=date(2026, 12, 4), log=lambda *_: None)
    st = dict(zip(new.html_url, new.text_status))
    assert st["https://x/old"] == "ok" and st["https://x/f1"] == "ok"
    assert st["https://x/f2"] == "fetch_error"          # refused: recorded
    assert "https://x/a1" not in st and F.calls == 2    # older row not asked after the refusal
    assert s["left_for_next_run"] == 1
    assert parties == {"https://x/f1": "P and Q"} and s["refused"] and len(new) == 3
    assert new.html_url.is_unique and "text_note" in new.columns


def test_update_text_caps_rows_and_reports_the_rest():
    a = pd.DataFrame({"html_url": [f"https://x/{i}" for i in range(5)], "citation": "c", "case_number": "n",
                      "pdf_url": None, "issuance_date": "2026-11-20"})
    f = pd.DataFrame({"html_url": [], "case_number": [], "pdf_url": [], "issuance_date": []})
    empty = pd.DataFrame(columns=["html_url", "table", "citation", "case_number", "text_status",
                                  "text_source", "text_chars", "text"])

    class F:
        refused = False
        get = staticmethod(lambda u: (200, page("T").encode(), ""))
    new, _, s = TR.update_text(a, f, empty, F(), today=date(2026, 12, 4), max_rows=2, log=lambda *_: None)
    assert s["fetched"] == 2 and s["left_for_next_run"] == 3 and len(new) == 2


def _scan_setup(n=5):
    a = pd.DataFrame({"html_url": [f"https://x/{i}" for i in range(n)], "citation": "c", "case_number": "n",
                      "pdf_url": [f"https://x/{i}.pdf" for i in range(n)], "issuance_date": "2026-11-20"})
    f = pd.DataFrame({"html_url": [], "case_number": [], "pdf_url": [], "issuance_date": []})
    empty = pd.DataFrame(columns=["html_url", "table", "citation", "case_number", "text_status",
                                  "text_source", "text_chars", "text"])
    return a, f, empty


def test_update_text_stops_at_the_ocr_cap(monkeypatch):
    a, f, empty = _scan_setup()
    monkeypatch.setattr(TR, "pdftotext_bytes", lambda b: "")      # every PDF is a scan
    monkeypatch.setattr(TR.ocr, "ocr_pdf_bytes", lambda b: "scanned text")

    class F:
        refused = False
        get = staticmethod(lambda u: (200, b"x", "") if u.endswith(".pdf") else (200, page("", body="").encode(), ""))
    logs = []
    new, _, s = TR.update_text(a, f, empty, F(), today=date(2026, 12, 4), log=logs.append, max_ocr=2)
    assert s["ocr"] == 2 and s["fetched"] == 2 and s["left_for_next_run"] == 3
    assert set(new.text_status) == {"ok_ocr"} and "OCR cap" in s["stopped_early"]
    assert any(l.startswith("STOPPED EARLY") and "3 of 5" in l for l in logs)


def test_update_text_stops_at_the_time_budget():
    a, f, empty = _scan_setup()
    ticks = iter(range(0, 1000, 100))                             # the fake clock advances 100 s per look

    class F:
        refused = False
        get = staticmethod(lambda u: (200, page("T").encode(), ""))
    new, _, s = TR.update_text(a, f, empty, F(), today=date(2026, 12, 4), log=lambda *_: None, budget_s=250,
                               clock=lambda: next(ticks))
    assert s["fetched"] == 2 and "time budget" in s["stopped_early"] and s["left_for_next_run"] == 3


def test_update_text_without_a_cap_hit_reports_no_early_stop():
    a, f, empty = _scan_setup(2)

    class F:
        refused = False
        get = staticmethod(lambda u: (200, page("T").encode(), ""))
    _, _, s = TR.update_text(a, f, empty, F(), today=date(2026, 12, 4), log=lambda *_: None)
    assert s["stopped_early"] == "" and s["ocr"] == 0


# ---- merge keeps backfilled parties ------------------------------------------------------------
def test_merge_does_not_blank_existing_parties():
    old = pd.DataFrame({"html_url": ["a", "b"], "parties": ["P1", ""]})
    new = pd.DataFrame({"html_url": ["a", "c"], "parties": ["", ""]})
    m = refresh.merge(old, new).set_index("html_url")["parties"].to_dict()
    assert m == {"a": "P1", "b": "", "c": ""}


# ---- backfill ----------------------------------------------------------------------------------
def test_backfill_uses_cache_then_limited_fetch(tmp_path):
    for u, t in (("https://www.flra.gov/fsip/1", "In the Matter of X and Y"), ("https://www.flra.gov/fsip/2", "NO TITLE")):
        h = page(t) if t != "NO TITLE" else "<html></html>"
        (tmp_path / (cache_name(u) + ".html.gz")).write_bytes(gzip.compress(h.encode()))
    f = pd.DataFrame({"html_url": [f"https://www.flra.gov/fsip/{i}" for i in (1, 2, 3, 4, 5)],
                      "parties": ["", "", "", "", "KEEP"]})
    fetched = []
    df, s = BP.backfill(f, None, fetch_limit=1, cache=str(tmp_path),
                        fetch=lambda u: fetched.append(u) or page("Fetched A and B"))
    assert df.parties.tolist() == ["X and Y", "", "Fetched A and B", "", "KEEP"]
    assert fetched == ["https://www.flra.gov/fsip/3"]
    assert df.parties_source.tolist() == ["title", None, "title", None, "listing"]
    assert (s["empty_before"], s["filled"], s["empty_after"], s["no_title"], s["from_cache"], s["fetched"]) == (4, 2, 2, 1, 1, 1)
    df2, s2 = BP.backfill(f, None, fetch_limit=0, cache=str(tmp_path), fetch=lambda u: pytest.fail("network"))
    assert s2["fetched"] == 0 and s2["filled"] == 1


# ---- health ------------------------------------------------------------------------------------
TODAY = date(2026, 12, 4)


def good():
    a = pd.DataFrame({"citation": ["74 FLRA 680"], "case_number": ["0-AR-1"], "issuance_date": ["2026-11-28"],
                      "parties_or_detail": ["A and B"], "html_url": ["ua"]})
    f = pd.DataFrame({"case_number": ["2026 FSIP 006", "2020 FSIP 001"], "issuance_date": ["2026-11-25", "2020-01-01"],
                      "parties": ["SSA and AFGE", ""], "html_url": ["uf", "uf_old"]})
    t = pd.DataFrame({"html_url": ["ua", "uf", "uf_old"], "text_status": ["ok", "ok_pdf", "empty"]})
    return a, f, t


def test_health_passes_on_complete_data_and_old_empty_scan_is_not_flagged(capsys):
    a, f, t = good()
    r = H.run_checks(a, f, t, TODAY)
    assert all(x["ok"] for x in r), [x for x in r if not x["ok"]]
    assert H.main(a, f, t, TODAY) == 0
    assert "PASS" in capsys.readouterr().out


def test_health_fails_and_lists_each_gap(capsys, tmp_path, monkeypatch):
    a, f, t = good()
    t = t[t.html_url != "uf"]                                            # the 2026 FSIP 006 gap
    f.loc[0, "parties"] = ""                                             # recent FSIP without parties
    a.loc[0, "parties_or_detail"] = " "                                  # recent Authority missing a field
    a2 = pd.concat([a, a.assign(html_url="ub", citation="74 FLRA 668")], ignore_index=True)
    t = pd.concat([t, pd.DataFrame({"html_url": ["ub"], "text_status": ["fetch_error"]})], ignore_index=True)
    summary = tmp_path / "s.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert H.main(a2, f, t, TODAY) == 1
    bad = {x["name"]: x for x in H.run_checks(a2, f, t, TODAY) if not x["ok"]}
    assert set(bad) == {"text_row_for_every_decision", "recent_decisions_have_text",
                        "recent_fsip_have_parties", "recent_authority_fields"}
    assert any("uf" in x and "no row" in x for x in bad["recent_decisions_have_text"]["rows"])
    assert any("ub" in x and "fetch_error" in x for x in bad["recent_decisions_have_text"]["rows"])
    out = capsys.readouterr().out
    assert "FAIL" in out and "2026 FSIP 006" in out
    assert "FAIL" in summary.read_text()


def test_health_fails_when_source_is_stale():
    a, f, t = good()
    r = {x["name"]: x for x in H.run_checks(a, f, t, date(2027, 3, 1))}
    assert not r["source_not_stale"]["ok"]
    assert r["recent_decisions_have_text"]["ok"]  # nothing is "recent" any more

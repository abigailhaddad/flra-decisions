import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import flra

FX = os.path.join(os.path.dirname(__file__), "fixtures")


def load(n):
    return open(os.path.join(FX, n), encoding="utf-8").read()


def test_new_authority_page():
    d, p = flra.parse_page(load("auth_new.html"), 0)
    assert len(d) == 10 and p == []
    first = d[0]
    assert first["citation"] == "74 FLRA 660" and first["issuance_date"] == "2026-10-30"
    assert first["case_number"] == "0-AR-6112" and first["arbitrator"] == "Nicholas"
    assert first["pdf_url"].endswith("/system/files/decisions/v74_89.pdf")
    assert first["digest_url"] and first["pdf_size"] == "460.32 KB"
    assert "Federal Energy Regulatory Commission" in first["parties_or_detail"]


def test_old_authority_page_is_html_only():
    d, p = flra.parse_page(load("auth_old.html"), 500)
    assert len(d) == 10 and p == []
    assert all(r["pdf_url"] is None and r["html_url"] for r in d)
    assert d[0]["issuance_date"] == "1992-03-23"


def test_fsip_page():
    d, p = flra.parse_fsip_page(load("fsip_new.html"), 0)
    assert len(d) == 10 and p == []
    assert d[0]["case_number"] == "2024 FSIP 079" and d[0]["issuance_date"] == "2025-01-15"
    assert "AMERICAN FEDERATION OF GOVERNMENT EMPLOYEES" in d[0]["parties"]


def test_unparseable_row_is_reported_not_dropped():
    page = '<tr class="group-one first"><td>nothing</td></tr><tr class="group-one last"><td>x</td></tr>'
    d, p = flra.parse_page(page, 3)
    assert d == [] and p and p[0]["why"] == "not a metadata row"


def test_bad_date_is_flagged():
    assert flra.iso_date("Sept. 5, 2001") == "2001-09-05"
    assert flra.iso_date("garbage") is None


def test_fsip_blank_case_number_row_is_kept():
    page = open(os.path.join(os.path.dirname(__file__), "..", "raw", "fsip", "0002.html"), encoding="utf-8").read() if os.path.exists(
        os.path.join(os.path.dirname(__file__), "..", "raw", "fsip", "0002.html")) else None
    if page is None:
        return  # raw pages are untracked; run after crawling
    d, p = flra.parse_fsip_page(page, 2)
    assert len(d) == 10 and p == []
    assert d[0]["case_number"] == "" and d[0]["case_number_from_pdf_name"] == "22 FSIP 025"


def test_refresh_merge_keeps_old_and_new_wins():
    import pandas as pd
    import refresh
    old = pd.DataFrame({"html_url": ["a", "b"], "v": [1, 1]})
    new = pd.DataFrame({"html_url": ["b", "c"], "v": [2, 2]})
    m = refresh.merge(old, new).set_index("html_url")
    assert sorted(m.index) == ["a", "b", "c"] and m.loc["b", "v"] == 2


def test_date_sorted_page_reads_the_active_column():
    # Sorted by issuance date, FLRA adds "is-active" to that column's class; the cell pattern used to
    # require the class to end at the field name, so every date on these pages came back blank.
    d, p = flra.parse_page(load("auth_date_sorted.html"), 2000)
    assert len(d) == 10 and p == []
    assert d[0]["citation"] == "01 FLRA 75" and d[0]["issuance_date"] == "1979-01-23"
    assert all(r["issuance_date"] for r in d)


def test_alj_page_new():
    d, p = flra.parse_alj_page(load("alj_new.html"), 0)
    assert len(d) == 3 and p == []
    first = d[0]
    assert first["case_number"] == "SF-CA-22-0372" and first["issuance_date"] == "2025-06-23"
    assert first["judge"] == "Richard A. Pearson" and first["disposition"] == "Final"
    assert first["pdf_url"] == "https://www.flra.gov/system/files/decisions/SF-CA-22-0372.pdf" and first["pdf_size"] == "10.82 MB"
    assert first["html_url"].startswith("https://www.flra.gov/decisions/alj-decisions/")
    assert first["parties"].startswith("U.S. DEPARTMENT OF AGRICULTURE")
    assert d[1]["case_number"] == "WA-CA-21-0018 & WA-CA-22-0433"   # the entity is unescaped; the PDF name keeps %26


def test_alj_page_last_page_of_the_listing_is_the_oldest():
    d, p = flra.parse_alj_page(load("alj_old.html"), 101)
    assert len(d) == 7 and p == []
    assert all(r["pdf_url"] and r["html_url"] and r["parties"] and r["issuance_date"] for r in d)
    assert min(r["issuance_date"] for r in d) == "1991-07-23"


def test_health_alj_fields_flags_a_row_missing_its_date():
    import health as H
    import pandas as pd
    a = pd.DataFrame(columns=["citation", "case_number", "issuance_date", "parties_or_detail", "html_url"])
    f = pd.DataFrame(columns=["case_number", "issuance_date", "parties", "html_url"])
    t = pd.DataFrame(columns=["html_url", "text_status"])
    alj = pd.DataFrame([{"case_number": "SF-CA-22-0372", "issuance_date": "2025-06-23", "pdf_url": "x.pdf", "html_url": "h1"},
                        {"case_number": "AT-CA-1", "issuance_date": None, "pdf_url": None, "html_url": "h2"}])
    res = {r["name"]: r for r in H.run_checks(a, f, t, alj=alj)}
    assert not res["alj_fields"]["ok"] and len(res["alj_fields"]["rows"]) == 1
    assert "alj_fields" not in {r["name"] for r in H.run_checks(a, f, t)}   # optional: old callers unchanged

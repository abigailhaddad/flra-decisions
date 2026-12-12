"""Health check on the published dataset. Exits 1 if the data is incomplete, so the workflow run fails.

    python src/health.py            # reads the three tables from the Hugging Face dataset (live)

Run at the end of every refresh (.github/workflows/refresh.yml, job `report`). It checks the dataset as published,
not the refresh's own memory, so it also catches a refresh that "succeeded" but left a gap.

Checks (each prints PASS/FAIL, and the rows behind a FAIL are listed):
  1 text_row_for_every_decision     every Authority and FSIP decision has a decision_text row
  2 recent_decisions_have_text      every decision issued in the last RECENT_DAYS has text_status ok, ok_pdf or ok_ocr
  3 recent_fsip_have_parties        every FSIP decision issued in the last RECENT_DAYS has `parties`
  4 recent_authority_fields         recent Authority rows have citation, case_number, issuance_date, parties_or_detail
  5 source_not_stale                the newest decision in either table is not older than STALE_DAYS
  6 alj_fields                      every ALJ decision has case_number, issuance_date and a PDF or HTML link
                                    (ALJ decisions are rare since 2025, so they are left out of the staleness check)

"Recent" is by issuance date, because the tables carry no added-on date. A scanned PDF is OCR'd (ok_ocr); one that
OCR cannot read stays empty and fails check 2 for RECENT_DAYS days; that is deliberate (someone should look).
"""
import os, sys
from datetime import date, timedelta

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Window for "recent decisions must be complete". Two weeks: long enough for the daily job to retry a
# failed fetch several times, short enough that a gap is not hidden by the backlog of old scans.
RECENT_DAYS = 14
# The newest decision in either table must be at most this old. Since 2019 the longest gaps between decision
# dates (both tables together) were 83, 45, 43 and 42 days; Authority alone went 21 days between
# 2026-10-30 and 2026-11-20. 60 flags a dead source or a broken listing parser, and will false-alarm in a
# rare quiet stretch (the 83-day gap once).
STALE_DAYS = 60
OK_STATUSES = {"ok", "ok_pdf", "ok_ocr"}
AUTHORITY_REQUIRED = ["citation", "case_number", "issuance_date", "parties_or_detail"]
REPO = "abigailhaddad/flra-decisions"
LIST_LIMIT = 15  # rows shown per failing check


def _blank(s):
    return s.isna() | (s.astype(str).str.strip() == "")


def run_checks(authority, fsip, texts, today=None, alj=None):
    """Returns a list of dicts: name, ok, detail, rows (list of strings, the offenders)."""
    today = today or date.today()
    recent_from = (today - timedelta(days=RECENT_DAYS)).isoformat()
    stale_before = (today - timedelta(days=STALE_DAYS)).isoformat()
    res = []

    def add(name, bad, total, what):
        res.append({"name": name, "ok": len(bad) == 0, "checked": total,
                    "detail": f"{len(bad)} of {total} {what}", "rows": list(bad)})

    allrows = pd.concat([authority.assign(table="authority"), fsip.assign(table="fsip")], ignore_index=True)
    have = dict(zip(texts["html_url"], texts["text_status"]))
    label = lambda r: f"{r.table} {r.citation if r.table == 'authority' else r.case_number} " \
                      f"({r.issuance_date}) {r.html_url}"

    missing = [label(r) for r in allrows.itertuples() if r.html_url not in have]
    add("text_row_for_every_decision", missing, len(allrows), "decisions have no decision_text row")

    rec = allrows[allrows.issuance_date.astype(str) >= recent_from]
    not_ok = [label(r) + f" -> {have.get(r.html_url, 'no row')}" for r in rec.itertuples()
              if have.get(r.html_url) not in OK_STATUSES]
    add("recent_decisions_have_text", not_ok, len(rec), f"decisions of the last {RECENT_DAYS} days lack ok/ok_pdf/ok_ocr text")

    rf = fsip[fsip.issuance_date.astype(str) >= recent_from]
    nop = [f"{r.case_number} ({r.issuance_date}) {r.html_url}" for r in rf.itertuples() if not str(r.parties or "").strip()]
    add("recent_fsip_have_parties", nop, len(rf), f"recent FSIP decisions have empty parties")

    ra = authority[authority.issuance_date.astype(str) >= recent_from]
    badf = []
    for r in ra.to_dict("records"):
        miss = [c for c in AUTHORITY_REQUIRED if c not in r or _blank(pd.Series([r[c]])).iloc[0]]
        if miss:
            badf.append(f"{r.get('citation')} {r.get('html_url')} missing {','.join(miss)}")
    add("recent_authority_fields", badf, len(ra), f"recent Authority rows miss a required field")

    dates = pd.concat([authority.issuance_date, fsip.issuance_date]).dropna().astype(str)
    newest = dates.max() if len(dates) else ""
    stale = [f"newest decision is {newest or 'none'}; cutoff {stale_before}"] if not newest or newest < stale_before else []
    res.append({"name": "source_not_stale", "ok": not stale, "checked": len(dates),
                "detail": f"newest decision {newest}, must be on/after {stale_before}", "rows": stale})
    if alj is not None:
        bl = {c: _blank(alj[c]) for c in ("case_number", "issuance_date", "pdf_url", "html_url")}
        bad_mask = bl["case_number"] | bl["issuance_date"] | (bl["pdf_url"] & bl["html_url"])
        badj = [f"{r.case_number} ({r.issuance_date}) {r.html_url}" for r in alj[bad_mask].itertuples()]
        add("alj_fields", badj, len(alj), "ALJ rows miss case_number, issuance_date or both links")
    return res


def render(results, today=None):
    lines = [f"Health check {today or date.today()}", "", "| check | result | detail |", "|---|---|---|"]
    for r in results:
        lines.append(f"| {r['name']} | {'PASS' if r['ok'] else 'FAIL'} | {r['detail']} |")
    for r in results:
        if not r["ok"]:
            lines += ["", f"{r['name']}: first {min(len(r['rows']), LIST_LIMIT)} of {len(r['rows'])}"]
            lines += [f"- {x}" for x in r["rows"][:LIST_LIMIT]]
    return "\n".join(lines)


def main(authority=None, fsip=None, texts=None, today=None, alj=None):
    if authority is None:
        from hf_retry import hf_retry
        get = lambda n: hf_retry(pd.read_parquet, f"https://huggingface.co/datasets/{REPO}/resolve/main/{n}.parquet")
        authority, fsip, texts, alj = get("authority_decisions"), get("fsip_decisions"), get("decision_text"), get("alj_decisions")
    results = run_checks(authority, fsip, texts, today, alj)
    out = render(results, today)
    print(out)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(out + "\n")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())

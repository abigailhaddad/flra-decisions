"""One-time read of FLRA's whole ALJ decision listing into out/alj_decisions.parquet; uploads only with --upload.

    python src/backfill_alj.py             # read every page twice, write out/alj_decisions.parquet and out/alj_report.json
    python src/backfill_alj.py --upload    # the same, then upload alj_decisions.parquet (needs HF_TOKEN)

The listing (https://www.flra.gov/decisions/alj-decisions) is read newest first and then oldest first by issuance
date, and the two passes are unioned by decision page: the FSIP listing orders same-date rows unstably, so one pass
can miss a row and repeat another, and the ALJ listing is the same software. The run stops without writing if the
union does not equal the "Displaying 1 - 10 of N" total the listing prints, or if a page parses with problems.
flra.gov refuses many cloud addresses (403), so this is meant to run from a home connection; the daily refresh then
keeps the table current from the first pages, like the other two tables.
"""
import json, os, re, sys, time

import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
import flra
from refresh import REPO, distinct_keys, get_page
from hf_retry import hf_retry

URL = "https://www.flra.gov/decisions/alj-decisions"
PASSES = {"desc": URL + "?page={}", "asc": URL + "?decision_text=&order=issuance_date&sort=asc&page={}"}


def total(page_html):
    m = re.search(r"Displaying \d+ - \d+ of ([\d,]+)", page_html)
    return int(m.group(1).replace(",", "")) if m else None


def read_pass(url, pause=2.0):
    rows, n_total, p = [], None, 0
    while True:
        time.sleep(pause)
        r = get_page(url.format(p))
        if r.status_code != 200:
            sys.exit(f"STOP: HTTP {r.status_code} on {url.format(p)}; nothing written")
        if p == 0:
            n_total = total(r.text)
        d, problems = flra.parse_alj_page(r.text, p)
        if problems:
            sys.exit(f"STOP: page {p} has {len(problems)} problems, e.g. {problems[0]}; nothing written")
        if not d:
            break
        rows += d
        p += 1
        if n_total and p * 10 >= n_total + 10:   # past the last page
            break
    return rows, n_total


def main():
    upload = "--upload" in sys.argv
    if upload and not os.environ.get("HF_TOKEN"):
        from huggingface_hub import get_token
        if not get_token():
            sys.exit("STOP: no Hugging Face token; nothing read")
    frames, totals = [], {}
    for name, url in PASSES.items():
        rows, totals[name] = read_pass(url)
        print(f"{name}: {len(rows)} rows read, listing says {totals[name]}", flush=True)
        frames.append(pd.DataFrame(rows))
    both = pd.concat(frames, ignore_index=True).drop(columns="listing_page")
    df, collisions = distinct_keys(both, None)
    df = df.sort_values(["issuance_date", "case_number"], ascending=[False, True], na_position="last").reset_index(drop=True)
    expected = totals["desc"]
    report = {"listing_total": expected, "rows_read": {k: len(f) for k, f in zip(PASSES, frames)},
              "decisions": len(df), "key_collisions": collisions,
              "date_min": str(df["issuance_date"].min()), "date_max": str(df["issuance_date"].max()),
              "no_pdf": int(df["pdf_url"].isna().sum()), "no_html": int(df["html_url"].isna().sum()),
              "no_date": int(df["issuance_date"].isna().sum())}
    print(json.dumps(report, indent=1))
    if expected is None or len(df) != expected:
        sys.exit(f"STOP: {len(df)} decisions after the union, listing says {expected}; nothing written")
    if not df["html_url"].is_unique:
        sys.exit("STOP: duplicate html_url after keying; nothing written")
    os.makedirs("out", exist_ok=True)
    df.to_parquet("out/alj_decisions.parquet", index=False)
    json.dump(report, open("out/alj_report.json", "w"), indent=1)
    if upload:
        from huggingface_hub import HfApi
        hf_retry(HfApi().upload_file, path_or_fileobj="out/alj_decisions.parquet", path_in_repo="alj_decisions.parquet",
                 repo_id=REPO, repo_type="dataset",
                 commit_message=f"Add alj_decisions.parquet: {len(df)} ALJ decisions, the whole listing")
        print("uploaded alj_decisions.parquet")


if __name__ == "__main__":
    main()

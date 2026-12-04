"""Fill empty `parties` in fsip_decisions.parquet, writing a new parquet; uploads nothing.

    python src/backfill_parties.py                       # no network: only rows whose page is cached
    python src/backfill_parties.py --fetch-limit 30      # also fetch up to 30 uncached pages (1 request/second)
    python src/backfill_parties.py --in out/fsip_decisions.parquet --out out/fsip_decisions_parties.parquet

Order of sources per row with empty parties: (1) the page saved in raw/text_html (from the 2026-11-16 text
fetch), (2) a page fetched now, only with --fetch-limit. The decision text (out/decision_text.parquet) is used
only to repair a title whose words are glued together (see fsip_parties.py). Non-empty parties are never
changed. Writes a `parties_source` column ("listing", "title", "title+caption", "title+and_split") and a proof
CSV next to the output (url, case number, parties, source) for spot-checks. Rows left empty are counted.
"""
import argparse, gzip, os, sys, time

import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_text import cache_name
from fsip_parties import parties_from_page

UA = "decision-text-mirror"
PAUSE = 1.0
CACHE = os.path.join("raw", "text_html")


def cached_page(url, cache=CACHE):
    p = os.path.join(cache, cache_name(url) + ".html.gz")
    return gzip.decompress(open(p, "rb").read()).decode("utf-8", "replace") if os.path.exists(p) else None


def backfill(fsip, texts, fetch_limit=0, cache=CACHE, fetch=None, log=print):
    """Returns (new_df, stats). fetch(url) -> html or None; default is requests with UA, PAUSE apart."""
    df = fsip.copy()
    if "parties_source" not in df.columns:
        df["parties_source"] = None
    tx = dict(zip(texts["html_url"], texts["text"])) if texts is not None else {}
    blank = df["parties"].fillna("").astype(str).str.strip() == ""
    df.loc[~blank & df["parties_source"].isna(), "parties_source"] = "listing"
    stats = {"empty_before": int(blank.sum()), "from_cache": 0, "fetched": 0, "fetch_failed": 0, "no_title": 0}
    session = None
    for i in df.index[blank]:
        url = df.at[i, "html_url"]
        page = cached_page(url, cache) if isinstance(url, str) else None
        how = "from_cache"
        if page is None and isinstance(url, str) and stats["fetched"] < fetch_limit:
            if fetch is None:
                session = session or requests.Session()
                session.headers["User-Agent"] = UA
                time.sleep(PAUSE)
                try:
                    r = session.get(url, timeout=60)
                    page = r.text if r.status_code == 200 else None
                except requests.RequestException:
                    page = None
            else:
                page = fetch(url)
            stats["fetched"] += 1
            how = "fetched"
            if page is None:
                stats["fetch_failed"] += 1
                log(f"fetch failed {url}")
                continue
        if page is None:
            continue
        parties, src = parties_from_page(page, tx.get(url, ""))
        if not parties:
            stats["no_title"] += 1
            continue
        df.at[i, "parties"], df.at[i, "parties_source"] = parties, src
        if how == "from_cache":
            stats["from_cache"] += 1
    still = df["parties"].fillna("").astype(str).str.strip() == ""
    stats["empty_after"] = int(still.sum())
    stats["filled"] = stats["empty_before"] - stats["empty_after"]
    return df, stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src", default="out/fsip_decisions.parquet")
    ap.add_argument("--out", default="out/fsip_decisions_parties.parquet")
    ap.add_argument("--text", default="out/decision_text.parquet")
    ap.add_argument("--fetch-limit", type=int, default=0)
    a = ap.parse_args()
    texts = pd.read_parquet(a.text) if os.path.exists(a.text) else None
    df, stats = backfill(pd.read_parquet(a.src), texts, a.fetch_limit)
    df.to_parquet(a.out, index=False)
    df[["html_url", "case_number", "parties", "parties_source"]].to_csv(a.out.replace(".parquet", "_proof.csv"), index=False)
    print(stats, "->", a.out)


if __name__ == "__main__":
    main()

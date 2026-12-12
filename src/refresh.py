"""Daily refresh: read the first pages of FLRA's three listings (Authority, FSIP, ALJ), merge into the Hugging Face tables, upload.

    python src/refresh.py            # needs HF_TOKEN
    python src/refresh.py --dry-run

New decisions appear at the top of each listing (sorted newest first), so the first PAGES pages are enough.
Rows are keyed by html_url (see distinct_keys for the rare URL shared by two decisions); new wins, rows no longer listed are kept. The run stops without uploading if a
fetch fails, a page parses to nothing, or the merge would shrink a table.

Then, in the same run, text is fetched for every decision without a decision_text row and for earlier
failures (src/text_refresh.py), FSIP `parties` are filled from each page's title (src/fsip_parties.py), and
all three tables are uploaded together if anything changed. A text failure is recorded as a row status, not
raised. src/health.py runs afterwards (separate workflow step) and fails the run if the data has a gap.
"""
import os, sys, time
import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(__file__))
import flra
from hf_retry import hf_retry
import text_refresh

UA = "abigailhaddad-research (github.com/abigailhaddad/flra-decisions)"
REPO = "abigailhaddad/flra-decisions"
PAGES = 5
KINDS = {"authority_decisions": ("https://www.flra.gov/decisions/authority-decisions?page={}", flra.parse_page),
         "fsip_decisions": ("https://www.flra.gov/decisions/fsip-decisions?page={}", flra.parse_fsip_page),
         "alj_decisions": ("https://www.flra.gov/decisions/alj-decisions?page={}", flra.parse_alj_page)}
# alj_decisions has no listing_page column: it was built by src/backfill_alj.py from two passes of the listing (newest
# and oldest first), so a page number would mean different things on different rows. No text is fetched for it yet.
NO_LISTING_PAGE = {"alj_decisions"}


def merge(old, new):
    """New wins by html_url; rows only in old are kept. One exception: the FSIP listing leaves `parties` empty,
    so a non-empty `parties` already in old is not overwritten by an empty one from the listing."""
    if "parties" in new.columns and "parties" in old.columns:
        prev = old.set_index("html_url")["parties"]
        prev = prev[prev.fillna("").astype(str).str.strip() != ""]
        new = new.copy()
        blank = new["parties"].fillna("").astype(str).str.strip() == ""
        new.loc[blank, "parties"] = new.loc[blank, "html_url"].map(prev).fillna(new.loc[blank, "parties"])
    kept = old[~old["html_url"].isin(set(new["html_url"]))]
    return pd.concat([new, kept], ignore_index=True)


def _ident(r):
    """What tells two decisions apart when their html_url is the same: case number, citation, or PDF file name."""
    for c in ("case_number", "citation"):
        v = r.get(c)
        if isinstance(v, str) and v.strip():
            return v.strip().replace(" ", "_")
    return os.path.basename(str(r.get("pdf_url") or "")) or "row"


def distinct_keys(new, old):
    """Give each listed decision its own html_url key. FLRA's FSIP pages are /fsip/<year>fs_ for the first
    decision of a year and /fsip/<year>fs_-1, -2 ... after it (38 rows today have the bare form, one per year).
    If a later row ever comes back under a URL that another decision already holds (same html_url, different
    pdf_url, in this listing or in `old`), merging by html_url alone would drop it as a repeat or overwrite the
    other decision. Such a row is keyed `<html_url>#<case number>`. An identical repeat of a row is dropped.
    Returns (new, number of rows that needed a new key)."""
    new = new.drop_duplicates(["html_url", "pdf_url"]).copy()
    held = {}
    if old is not None and len(old):
        held = {u: p for u, p in zip(old["html_url"], old["pdf_url"])}
    taken = {}
    keys, changed = [], 0
    for r in new.to_dict("records"):
        u = r["html_url"]
        other = taken.get(u, held.get(u, r["pdf_url"]))
        if isinstance(u, str) and not (other == r["pdf_url"] or (pd.isna(other) and pd.isna(r["pdf_url"]))):
            u = f"{u}#{_ident(r)}"
            changed += 1
        taken.setdefault(u, r["pdf_url"])
        keys.append(u)
    new["html_url"] = keys
    return new, changed


# Exit code when flra.gov answers 403/429. The workflow reads it to say "refused by flra.gov" in the failure
# report; the other failures exit 1.
EXIT_REFUSED = 3


def get_page(url, get=requests.get, sleep=time.sleep, tries=3, wait=30):
    """GET one listing page. 5xx and connection errors are retried (wait, 2*wait s); 403/429 never are, because
    FLRA's refusal depends on the caller's address, so the same address will be refused again. Returns a response
    (whatever status the last try got) or raises the last connection error."""
    for i in range(tries):
        try:
            r = get(url, headers={"User-Agent": UA}, timeout=60)
            if r.status_code < 500 or i == tries - 1:
                return r
            print(f"HTTP {r.status_code} on {url}; retry {i + 1} in {wait * 2 ** i}s", flush=True)
        except requests.RequestException as e:
            if i == tries - 1:
                raise
            print(f"{type(e).__name__} on {url}; retry {i + 1} in {wait * 2 ** i}s", flush=True)
        sleep(wait * 2 ** i)


def fetch_new(url, parser, pause=2.0):
    rows = []
    for p in range(PAGES):
        time.sleep(pause)
        r = get_page(url.format(p))
        if r.status_code in (403, 429):
            print(f"STOP: {r.status_code} (refused by flra.gov, not an error in this code) on page {p}; nothing uploaded")
            sys.exit(EXIT_REFUSED)
        if r.status_code != 200:
            sys.exit(f"STOP: {r.status_code} on page {p}; nothing uploaded")
        d, problems = parser(r.text, p)
        if not d or problems:
            sys.exit(f"page {p} parsed to {len(d)} rows with {len(problems)} problems; nothing uploaded")
        rows += d
    return pd.DataFrame(rows)


def heartbeat():
    """A run that fetched everything fine and found nothing new leaves no commit, so the age of the last successful
    refresh could not be told from a dead one. This commit (title starts "Refresh:", like a data commit) records
    the success; src/refreshed_today.py --max-age-hours reads it, and the workflow fails when it is too old."""
    from datetime import datetime, timezone
    from huggingface_hub import CommitOperationAdd, HfApi
    os.makedirs("out", exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open("out/last_refresh.json", "w") as fh:
        fh.write('{"last_successful_refresh_utc": "%s", "new_rows": 0}\n' % now)
    hf_retry(HfApi().create_commit, repo_id=REPO, repo_type="dataset",
             operations=[CommitOperationAdd(path_in_repo="last_refresh.json", path_or_fileobj="out/last_refresh.json")],
             commit_message="Refresh: heartbeat, nothing new")


def main():
    dry = "--dry-run" in sys.argv
    out, summary = {}, {}
    for name, (url, parser) in KINDS.items():
        old = hf_retry(pd.read_parquet, f"https://huggingface.co/datasets/{REPO}/resolve/main/{name}.parquet")
        listed = fetch_new(url, parser)
        if name in NO_LISTING_PAGE:
            listed = listed.drop(columns="listing_page", errors="ignore")
        new, collisions = distinct_keys(listed, old)
        if collisions:
            print(f"{name}: {collisions} listed rows share an html_url with a different decision; keyed <html_url>#<case number>")
        merged = merge(old, new)
        if len(merged) < len(old):
            sys.exit(f"{name}: would shrink the table; nothing uploaded")
        assert merged["html_url"].is_unique
        out[name] = merged
        summary[name] = {"rows": len(merged), "added": len(merged) - len(old), "key_collisions": collisions}
    texts = hf_retry(pd.read_parquet, f"https://huggingface.co/datasets/{REPO}/resolve/main/decision_text.parquet")
    texts, parties, tsum = text_refresh.update_text(out["authority_decisions"], out["fsip_decisions"], texts,
                                                    text_refresh.Fetcher())
    fs = out["fsip_decisions"]
    empty = fs["parties"].isna() | (fs["parties"].astype(str).str.strip() == "")
    fill = empty & fs["html_url"].isin(parties)
    fs.loc[fill, "parties"] = fs.loc[fill, "html_url"].map(parties)
    summary["decision_text"] = {"rows": len(texts), **tsum}
    summary["fsip_parties_filled"] = int(fill.sum())
    print(summary)
    changed = any(summary[k]["added"] for k in KINDS) or tsum["fetched"] > 0 or fill.any()
    if dry or not changed:
        print("dry run" if dry else "nothing new")
        if tsum["refused"] and not dry:
            print("STOP: flra.gov refused (403/429) while fetching decision text; rows left for the next run")
            sys.exit(EXIT_REFUSED)
        if not dry:
            heartbeat()
        return
    from huggingface_hub import CommitOperationAdd, HfApi
    os.makedirs("out", exist_ok=True)
    ops = []
    for name, df in {**out, "decision_text": texts}.items():
        df.to_parquet(f"out/{name}.parquet", index=False)
        ops.append(CommitOperationAdd(path_in_repo=f"{name}.parquet", path_or_fileobj=f"out/{name}.parquet"))
    hf_retry(HfApi().create_commit, repo_id=REPO, repo_type="dataset", operations=ops,
             commit_message="Refresh: " + ", ".join(f"+{summary[k]['added']} {k}" for k in KINDS)
             + f", text for {tsum['fetched']} rows, {int(fill.sum())} FSIP parties")
    if tsum["refused"]:  # uploaded what we had; fail the try so another runner (or the Mac) finishes the rest
        print("STOP: flra.gov refused (403/429) while fetching decision text; uploaded what was fetched")
        sys.exit(EXIT_REFUSED)


if __name__ == "__main__":
    main()

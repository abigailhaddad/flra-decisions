"""Has today's refresh already succeeded? Exit 0 = yes (nothing to do), 1 = no (go ahead).

    python src/refreshed_today.py            # used by the workflow's gate job and by ops/mac_fallback.sh
    python src/refreshed_today.py --why      # also say which evidence was found

"Today" is the UTC date. Evidence, any one is enough:
  1. a Hugging Face commit today whose message starts "Refresh:" (what refresh.py writes, wherever it ran);
  2. the Mac fallback's own marker file (path in $FLRA_MARKER_DIR), written after its successful run.
A successful GitHub run is NOT evidence: a slot whose tries were all refused still ends "success" (the tries
continue on error so the next slot can retry), so counting it would skip the rest of the day. The cost: on a day
with nothing new (no commit), every slot refreshes again, a few listing-page requests each.
If a source cannot be reached it counts as "no evidence", so a failed lookup can cause one extra refresh but
never a skipped one.
"""
import os, sys
from datetime import datetime, timezone


REPO = "abigailhaddad/flra-decisions"
WORKFLOW = "refresh.yml"


def today_utc(now=None):
    return (now or datetime.now(timezone.utc)).date().isoformat()


def hf_commit_today(day):
    try:
        from huggingface_hub import HfApi
        for c in HfApi().list_repo_commits(REPO, repo_type="dataset"):
            if c.created_at.astimezone(timezone.utc).date().isoformat() < day:
                break
            if c.title.startswith("Refresh:"):
                return f"Hugging Face commit {c.commit_id[:8]} '{c.title[:60]}' at {c.created_at.isoformat()}"
    except Exception:  # unreachable Hub = no evidence
        return None
    return None


def marker_today(day, marker_dir=None):
    marker_dir = marker_dir or os.environ.get("FLRA_MARKER_DIR")
    if not marker_dir:
        return None
    p = os.path.join(marker_dir, "last_success")
    try:
        with open(p) as fh:
            stamp = fh.read().strip()
    except OSError:
        return None
    return f"Mac marker {p}: {stamp}" if stamp.startswith(day) else None


def evidence(day=None):
    day = day or today_utc()
    for f in (hf_commit_today, marker_today):
        found = f(day)
        if found:
            return found
    return None


if __name__ == "__main__":
    found = evidence()
    if "--why" in sys.argv or found:
        print(found or "no successful refresh found for today (UTC)")
    sys.exit(0 if found else 1)

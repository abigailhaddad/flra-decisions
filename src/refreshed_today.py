"""Has today's refresh already succeeded? Exit 0 = yes (nothing to do), 1 = no (go ahead).

    python src/refreshed_today.py            # used by the workflow's gate job and by ops/mac_fallback.sh
    python src/refreshed_today.py --why      # also say which evidence was found
    python src/refreshed_today.py --slot "5 20 * * *"   # the day that slot was due, even if it starts after midnight

"Today" is the UTC date. GitHub can start a slot hours late (on 2026-12-23 the 20:05 slot started at 00:11), so the
workflow passes the slot's cron line with --slot and a slot that starts after midnight is judged by the day it was due.
Evidence, any one is enough:
  1. a Hugging Face commit today whose message starts "Refresh:" (what refresh.py writes, wherever it ran);
  2. the Mac fallback's own marker file (path in $FLRA_MARKER_DIR), written after its successful run.
A successful GitHub run is NOT evidence: a slot whose tries were all refused still ends "success" (the tries
continue on error so the next slot can retry), so counting it would skip the rest of the day. The cost: on a day
with nothing new (no commit), every slot refreshes again, a few listing-page requests each.
With --max-age-hours N it instead checks how long ago the last successful refresh was (exit 1 if over N).
If a source cannot be reached it counts as "no evidence", so a failed lookup can cause one extra refresh but
never a skipped one.
"""
import os, sys
from datetime import datetime, timedelta, timezone


REPO = "abigailhaddad/flra-decisions"
WORKFLOW = "refresh.yml"


def today_utc(now=None):
    return (now or datetime.now(timezone.utc)).date().isoformat()


def slot_day(cron, now=None):
    """UTC date on which the daily slot `cron` ("minute hour * * *") was last due."""
    now = now or datetime.now(timezone.utc)
    minute, hour, *rest = cron.split()
    if rest != ["*", "*", "*"]:
        raise ValueError(f"not a once-a-day cron line: {cron!r}")
    due = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    return today_utc(due if due <= now else due - timedelta(days=1))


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


def last_refresh_age_hours(now=None, commits=None):
    """(hours since the newest Hugging Face commit whose title starts "Refresh:", its description), or None when the
    Hub cannot be read or no such commit exists. refresh.py writes one on every successful run: a data commit when
    something was added, otherwise a "Refresh: heartbeat" commit."""
    now = now or datetime.now(timezone.utc)
    try:
        if commits is None:
            from huggingface_hub import HfApi
            commits = HfApi().list_repo_commits(REPO, repo_type="dataset")
        for c in commits:
            if c.title.startswith("Refresh:"):
                hours = (now - c.created_at.astimezone(timezone.utc)).total_seconds() / 3600
                return hours, f"{c.commit_id[:8]} '{c.title[:60]}' at {c.created_at.isoformat()}"
    except Exception:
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


def check_max_age(limit):
    """Exit code 1 when the last successful refresh is older than `limit` hours or cannot be found, else 0. Run by every
    slot of the workflow, so a missed final slot is caught by whichever run comes next."""
    got = last_refresh_age_hours()
    if got is None:
        print("FAILED: could not read the last successful refresh from Hugging Face")
        return 1
    hours, what = got
    print(f"last successful refresh {hours:.1f} hours ago (limit {limit:g}): {what}")
    if hours > limit:
        print(f"FAILED: no successful refresh for {hours:.1f} hours")
        return 1
    return 0


if __name__ == "__main__":
    if "--max-age-hours" in sys.argv:
        sys.exit(check_max_age(float(sys.argv[sys.argv.index("--max-age-hours") + 1])))
    day = slot_day(sys.argv[sys.argv.index("--slot") + 1]) if "--slot" in sys.argv else today_utc()
    found = evidence(day)
    if "--why" in sys.argv or found:
        print(found or f"no successful refresh found for {day} (UTC)")
    sys.exit(0 if found else 1)

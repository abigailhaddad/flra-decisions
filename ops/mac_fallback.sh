#!/bin/bash
# Mac fallback for the daily FLRA refresh. Run by launchd (ops/com.abigailhaddad.flra-refresh-fallback.plist).
#
# flra.gov refuses GitHub's runners on some addresses, so the Action sometimes cannot refresh. This script runs
# from the Mac's own (home) address after the Action's last slot of the day and does work only if nothing has
# refreshed the dataset today (UTC): no successful GitHub run, no "Refresh:" commit on Hugging Face, and no
# marker from an earlier run of this script (src/refreshed_today.py). If the Mac is refused too, it stops at
# the first 403 and does not retry until tomorrow's run.
#
# Log: ~/Library/Logs/flra-refresh/<UTC date>.log. Marker of the last success: .../last_success.
# On failure: a macOS notification and the file .../last_failure (deleted by the next success).
# Needs: uv, tesseract and poppler (brew), and a Hugging Face write token (`hf auth login`, cached in
# ~/.cache/huggingface/token). Never prints the token.
set -u
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
REPO="${FLRA_REPO:-$HOME/Documents/repos/flra-decisions}"
LOGDIR="$HOME/Library/Logs/flra-refresh"
mkdir -p "$LOGDIR"
LOG="$LOGDIR/$(date -u +%Y-%m-%d).log"
export FLRA_MARKER_DIR="$LOGDIR"
# No 45-minute job limit here: allow a long OCR backlog (about 50 s per scanned PDF).
export REFRESH_MAX_OCR="${REFRESH_MAX_OCR:-200}" REFRESH_TIME_BUDGET_S="${REFRESH_TIME_BUDGET_S:-7200}"

# Seconds to wait for Hugging Face to answer, commits included (default 10; see refresh.yml).
export HF_HUB_DOWNLOAD_TIMEOUT=60

say() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$LOG"; }
notify() { osascript -e "display notification \"$1\" with title \"FLRA refresh fallback\"" >/dev/null 2>&1; }
run() { (cd "$REPO" && uv run --quiet --with-requirements requirements.txt "$@") >> "$LOG" 2>&1; }

say "start (host $(hostname -s))"
if [ ! -d "$REPO/src" ]; then say "FAIL: no repo at $REPO"; notify "repo not found at $REPO"; exit 1; fi

# Use the newest main if the checkout is on main with no local changes; otherwise run what is checked out.
if [ "$(git -C "$REPO" branch --show-current)" = main ] && [ -z "$(git -C "$REPO" status --porcelain --untracked-files=no)" ]; then
  git -C "$REPO" pull --ff-only -q >> "$LOG" 2>&1 || say "warning: git pull failed; running the checked-out code"
fi

if run python src/refreshed_today.py --why; then
  say "already refreshed today; nothing to do"
  exit 0
fi
say "no refresh found for today (UTC); refreshing from this Mac"

run python src/refresh.py
code=$?
if [ "$code" -eq 0 ]; then
  date -u +%Y-%m-%dT%H:%M:%SZ > "$LOGDIR/last_success"
  rm -f "$LOGDIR/last_failure"
  say "OK: refresh finished"
  exit 0
fi

if [ "$code" -eq 3 ]; then why="flra.gov refused this Mac too (HTTP 403/429); not retrying until tomorrow's run"
else why="refresh.py exited with code $code"; fi
say "FAIL: $why"
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $why (log: $LOG)" > "$LOGDIR/last_failure"
notify "$why. See $LOG"
exit "$code"

# Mac fallback for the daily refresh

flra.gov answers 403 to GitHub-hosted runners that leave from Azure addresses, so some days all three
tries in a run are refused. The workflow now runs in four slots a day (11:05, 14:05, 17:05, 20:05 UTC) and
skips once one has succeeded. If the last slot also fails, `mac_fallback.sh` refreshes from the Mac.

Install (launchd does not read the repo copy; this copies the plist and loads it):

    mkdir -p ~/Library/Logs/flra-refresh
    cp ~/Documents/repos/flra-decisions/ops/com.abigailhaddad.flra-refresh-fallback.plist ~/Library/LaunchAgents/
    launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.abigailhaddad.flra-refresh-fallback.plist

Test it now without waiting for 18:00 (does nothing if today is already refreshed):

    launchctl kickstart gui/$(id -u)/com.abigailhaddad.flra-refresh-fallback
    tail -f ~/Library/Logs/flra-refresh/$(date -u +%Y-%m-%d).log

Remove:

    launchctl bootout gui/$(id -u)/com.abigailhaddad.flra-refresh-fallback
    rm ~/Library/LaunchAgents/com.abigailhaddad.flra-refresh-fallback.plist

Where to look: `~/Library/Logs/flra-refresh/` has one log per UTC day, `last_success` (timestamp of the last
Mac refresh) and `last_failure` (present only while the newest run failed; a macOS notification is also shown).
The script uses the checkout at `~/Documents/repos/flra-decisions` (pulls main only if that checkout is on main
and clean) and the Hugging Face token cached by `hf auth login`.

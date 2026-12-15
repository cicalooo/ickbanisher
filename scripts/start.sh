#!/usr/bin/env bash
# Resume learning after scripts/pause.sh: re-enable and start the distill
# timer. If a scheduled run was missed while paused, the timer's
# Persistent=true makes it fire now.
set -euo pipefail

systemctl --user show-environment >/dev/null || { echo "ickbanisher needs a systemd user session" >&2; exit 1; }

# A manual start supersedes any pending timed resume from pause.sh --for.
systemctl --user stop ickbanisher-unpause.timer 2>/dev/null || true
systemctl --user enable --now ickbanisher-distill.timer

next="$(systemctl --user show ickbanisher-distill.timer -p NextElapseUSecRealtime --value 2>/dev/null || true)"
if [[ -n $next && $next != n/a* ]]; then
  echo "Learning resumed. Next run: $next"
else
  echo "Learning resumed (runs at 10:00 and 20:00; see: systemctl --user list-timers ickbanisher-distill.timer)"
fi

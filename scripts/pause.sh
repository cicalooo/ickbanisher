#!/usr/bin/env bash
# Pause learning (LLM calls only): stop the distill timer and any distill run
# already in flight. The bridge keeps running, so hiding and block/allow
# logging continue; queued blocks are learned after resuming.
#
#   scripts/pause.sh                 stop until start.sh or the next login
#   scripts/pause.sh --indefinite    also disable the timer, across reboots
#   scripts/pause.sh --for 2h        stop, then auto-resume after a duration
#                                    (systemd timespan: 30m, 2h, 1day, ...)
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/pause.sh [--indefinite | --for DURATION]
  (default)      stop the distill timer until scripts/start.sh or next login
  --indefinite   also disable the timer, so it stays off across reboots
  --for DURATION stop, then resume automatically after DURATION (e.g. 2h)
The bridge is untouched: hiding and logging continue while paused.
EOF
}

mode=stop
duration=
while (($#)); do
  case "$1" in
    --indefinite)
      [[ $mode == stop ]] || { echo "pause.sh: pick only one of --indefinite/--for" >&2; exit 2; }
      mode=disable
      ;;
    --for)
      [[ $mode == stop && $# -ge 2 ]] || { echo "pause.sh: pick only one of --indefinite/--for, and give a duration" >&2; exit 2; }
      mode=timed
      duration=$2
      shift
      ;;
    -h | --help) usage; exit 0 ;;
    *) echo "pause.sh: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

systemctl --user show-environment >/dev/null || { echo "ickbanisher needs a systemd user session" >&2; exit 1; }
script_dir="$(cd "$(dirname "$0")" && pwd)"

if [[ $mode == timed ]] && ! systemd-analyze timespan "$duration" >/dev/null 2>&1; then
  echo "pause.sh: invalid duration: $duration" >&2
  exit 2
fi

# Any earlier timed resume is superseded by this pause.
systemctl --user stop ickbanisher-unpause.timer 2>/dev/null || true

if [[ $mode == disable ]]; then
  systemctl --user disable --now ickbanisher-distill.timer
else
  systemctl --user stop ickbanisher-distill.timer
fi
# No-op when idle. Safe mid-call: distill holds no lock and only commits
# rules/cursor after the LLM replies, so an aborted run learns nothing.
systemctl --user stop ickbanisher-distill.service 2>/dev/null || true

case "$mode" in
  disable)
    echo "Paused indefinitely: the distill timer is disabled. Resume with scripts/start.sh"
    ;;
  timed)
    systemd-run --user --collect --unit=ickbanisher-unpause \
      --on-active="$duration" "$script_dir/start.sh"
    echo "Paused for $duration; learning resumes automatically (or run scripts/start.sh)."
    echo "Note: the timed resume does not survive logout/reboot; the timer is still enabled."
    ;;
  *)
    echo "Paused: the distill timer is stopped. Resume with scripts/start.sh"
    ;;
esac

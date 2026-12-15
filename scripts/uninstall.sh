#!/usr/bin/env bash
# Remove the units and the package. --purge also deletes config, token, rules and events.
set -euo pipefail

config="${XDG_CONFIG_HOME:-$HOME/.config}"
systemctl --user disable --now ickbanisher-bridge.service ickbanisher-distill.timer 2>/dev/null || true
systemctl --user stop ickbanisher-unpause.timer 2>/dev/null || true
rm -f "$config/systemd/user/ickbanisher-bridge.service" \
  "$config/systemd/user/ickbanisher-distill.service" \
  "$config/systemd/user/ickbanisher-distill.timer"
systemctl --user daemon-reload
uv tool uninstall ickbanisher 2>/dev/null || pipx uninstall ickbanisher 2>/dev/null || true

if [[ "${1:-}" == "--purge" ]]; then
  rm -rf "$config/ickbanisher" "${XDG_STATE_HOME:-$HOME/.local/state}/ickbanisher"
  echo "Removed config and state."
fi
echo "Uninstalled. Remove the userscript from Violentmonkey by hand."

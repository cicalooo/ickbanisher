#!/usr/bin/env bash
# Idempotent user-level install: package, systemd user units, then the userscript link.
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "ickbanisher needs Python 3.11+" >&2; exit 1; }
systemctl --user show-environment >/dev/null || { echo "ickbanisher needs a systemd user session" >&2; exit 1; }

if command -v uv >/dev/null; then
  uv tool install --force --reinstall .
elif command -v pipx >/dev/null; then
  pipx install --force .
else
  echo "install uv or pipx first" >&2
  exit 1
fi

config="${XDG_CONFIG_HOME:-$HOME/.config}"
if ! command -v omp >/dev/null && ! grep -qs 'openai_compat' "$config/ickbanisher/config.toml"; then
  echo "note: omp is not on PATH; set backend = \"openai_compat\" in $config/ickbanisher/config.toml" >&2
fi

unit_dir="$config/systemd/user"
mkdir -p "$unit_dir"
install -m 0644 systemd/ickbanisher-bridge.service systemd/ickbanisher-distill.service \
  systemd/ickbanisher-distill.timer "$unit_dir/"
systemctl --user daemon-reload
systemctl --user enable ickbanisher-bridge.service ickbanisher-distill.timer
systemctl --user restart ickbanisher-bridge.service ickbanisher-distill.timer  # picks up a reinstall

echo "Open this link in the browser with Violentmonkey and click Install:"
"$HOME/.local/bin/ickbanisher" url

# Changelog

## 0.1.3 — 2026-12-15

- `ickbanisher restrict "<prose>" [--dry-run] [--yes]`: turn a prose restriction into pinned rules. The LLM proposes literal phrases under the same safety checks as learning (stance/sentence templates are filtered out), a diff is shown for confirmation, and accepted rules are saved as pinned (removable with `ickbanisher rm`).
- `scripts/pause.sh` / `scripts/start.sh`: stop LLM (distiller) calls temporarily, for a duration (`--for`), or indefinitely (`--indefinite`, disables the timer across reboots), and resume. The bridge keeps hiding and logging while paused.
- Provider outages are reported without dumping their HTML error page.

## 0.1.2 — 2026-12-13

First public release.

- **Userscript** (Violentmonkey, Firefox/Waterfox 121+ and Chrome):
  - hides posts, comments and search results
  - CSS pre-hide, so exact-name rules never flash on screen
  - `×`, `r/×` and `u/×` buttons, with 5-second undo
  - an outbox, so clicks survive a stopped bridge or a closed tab
  - rule entry with Alt+Shift+F
  - reveal mode, with **allow** for false positives
- **Bridge:**
  - localhost only, with token auth and a Host check
  - no CORS headers
  - input limits
  - serves the userscript with its address and token filled in
- **Distiller:**
  - learns literal phrases, subreddits and users from blocks
  - validator with a benign-headline guard and allow-event checks
  - a file lock so your own rules are never overwritten
  - backup, `rollback` and `audit.log`
- **Backends:**
  - `openai_compat`, restricted to one model, with `json_schema` output, `reasoning_effort`, and the key read from a private env file
  - `omp`
- systemd user units (bridge + timer at 10:00 and 20:00), plus install and uninstall scripts.

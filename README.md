# ickbanisher

[![ci](https://github.com/cicalooo/ickbanisher/actions/workflows/ci.yml/badge.svg)](https://github.com/cicalooo/ickbanisher/actions/workflows/ci.yml)

**Hide the Reddit posts you're tired of seeing, and let an LLM learn from what you hide.**

Click `×` on a post you don't want, and it's gone. Block a subreddit or a user with one click. Twice a day, ickbanisher sends your recent blocks to an LLM, which suggests short phrase rules that catch similar posts. Every suggestion is checked before it's used. Everything runs on your own Linux machine. Only the posts you blocked or allowed are sent to the LLM.

- Works on `www.reddit.com` in **Firefox/Waterfox** (121 or later) and **Chrome**, through [Violentmonkey](https://violentmonkey.github.io/).
- Hides posts, comments and search results. Posts are hidden before they appear on screen, so they never flash.
- The Python side has **no dependencies**: a small localhost service and a systemd timer.

`old.reddit.com` is not supported.

## How it works

```text
 Reddit page                     your machine
┌───────────────┐   rules    ┌────────────────────────┐   twice a day   ┌──────────────┐
│  userscript   │◄───────────│  bridge 127.0.0.1:47821│◄────────────────│  distiller   │──► LLM
│  hides posts, │   blocks   │  rules.json            │  learned rules  │  (systemd    │
│  × r/× u/×    │───────────►│  events.jsonl          │────────────────►│   timer)     │
└───────────────┘            └────────────────────────┘                 └──────────────┘
```

1. **Userscript.** It hides whatever matches your rules and adds small `×  r/×  u/×` buttons to each post. It sends your clicks to the bridge after a 5-second undo window. If the bridge is down, the clicks wait in the browser.
2. **Bridge.** A localhost-only HTTP service (`ickbanisher-bridge.service`) that stores your rules and a log of what you blocked or allowed.
3. **Distiller.** It runs at 10:00 and 20:00 (`ickbanisher-distill.timer`) and only calls the LLM when there are new blocks. The LLM proposes a change to the *learned* rules. Rules you added yourself are never changed.

## Requirements

- Linux with a systemd user session
- Python 3.11+, and [uv](https://docs.astral.sh/uv/) or [pipx](https://pipx.pypa.io/)
- [Violentmonkey](https://violentmonkey.github.io/). On Chrome, also switch on **Allow User Scripts** in Violentmonkey's extension details.
- An LLM: any OpenAI-compatible API (hosted or local), or the [`omp`](#llm-backends) CLI

## Install

```bash
git clone https://github.com/cicalooo/ickbanisher.git
cd ickbanisher
scripts/install.sh
```

The script installs the `ickbanisher` command, starts the bridge and the timer, and prints a link like this:

```
http://127.0.0.1:47821/<token>/ickbanisher.user.js
```

Open that link in the browser that has Violentmonkey, and click **Install**. You can print it again any time with `ickbanisher url`.

> **Install the script only from that link.** The file in this repo is a template: its bridge address and token are placeholders that the bridge fills in. A copy installed from the repo hides posts but can't reach the bridge, and its console says so.

Next, set up an LLM (below). Then open Reddit. Each post now has `×  r/×  u/×` above it.

## LLM backends

Put your settings in `~/.config/ickbanisher/config.toml`. Every key is optional and listed in [`config.example.toml`](config.example.toml).

### OpenAI-compatible API (recommended)

ickbanisher asks for exactly the model you set and never falls back to another. If a reply comes from a different model, it is refused and nothing is learned. This example uses Meta's Muse Ember 1.1:

```toml
backend = "openai_compat"
base_url = "https://api.meta.ai/v1"
model = "muse-ember-1.1"
reasoning_effort = "medium"     # Ember defaults to "max", which is slow and costly
api_key_env = "MODEL_API_KEY"
```

Any other OpenAI-compatible endpoint works the same way, for example a local server at `http://localhost:11434/v1`.

To store the key, run this in a terminal, paste the key (it isn't shown) and press Enter:

```bash
read -rs KEY; (umask 077; printf 'MODEL_API_KEY=%s\n' "$KEY" > ~/.config/ickbanisher/env); unset KEY
```

The file must contain `NAME=key` and be readable only by you (`chmod 600`). ickbanisher refuses to use it otherwise, and it never prints the file's contents.

### `omp`

`backend = "omp"` is the default. It runs the `omp` CLI headless with your existing `omp` provider setup. Be aware that `omp` can quietly switch to another model, including a local one, when its default model is unavailable. Use `openai_compat` if you need exactly one model.

## Using it

| On Reddit | What it does |
| --- | --- |
| `×` | Hides this post, and logs it as a block for the LLM to learn from |
| `r/×`, `u/×` | Blocks the subreddit or user straight away |
| **Undo** (bottom-left, for 5 s) | Cancels your last click |
| **Alt+Shift+F**, or Violentmonkey menu → *Add a rule* | Type a rule (syntax below) |
| Violentmonkey menu → *Show / hide hidden items* | Shows hidden items faded, with the rule that hid each one. Click **allow** on one that shouldn't be hidden; learned rules that would hide it are dropped at the next run |

**Rule syntax** (for the hotkey and the CLI):

| Rule | Hides |
| --- | --- |
| `r/sub` or `s:sub` | a subreddit |
| `u/user` or `u:user` | a user, including their comments |
| `d:example.com` | links to a domain and its subdomains |
| `k:some phrase` | a phrase anywhere in the title, flair or body, as whole words, ignoring case |
| `r/sub:some phrase` | that phrase, only inside r/sub |
| `k:/regex/i` | a JavaScript regex, with flags from `imsu` |

**Command line:**

```bash
ickbanisher list                  # every rule, pinned (yours) and learned
ickbanisher add 'k:some phrase'   # add a rule
ickbanisher rm r/somesub          # remove a rule, yours or learned
ickbanisher distill --dry-run     # ask the LLM now and show what would change, saving nothing
ickbanisher distill               # learn now instead of waiting for the timer
ickbanisher restrict "..." --dry-run  # preview pinned rules from a prose restriction, saving nothing
ickbanisher restrict "..."        # same, but confirm the diff and save as pinned rules
ickbanisher rollback              # undo the last learning run; your own rules stay
ickbanisher url                   # the userscript install link
```

To change the schedule, run `systemctl --user edit ickbanisher-distill.timer`. The logs are in `journalctl --user -u 'ickbanisher-*'`.

**Pausing learning (LLM calls):** the bridge never calls the LLM — only the distiller does — so pausing stops just the distill timer (and any run already in flight, which safely learns nothing). Hiding and block/allow logging keep working, and blocks logged while paused are learned on the next run after resuming.

```bash
scripts/pause.sh                 # stop until scripts/start.sh or the next login
scripts/pause.sh --for 2h        # stop, then resume automatically after a duration (e.g. 30m, 1day)
scripts/pause.sh --indefinite    # also disable the timer, so it stays off across reboots
scripts/start.sh                 # resume: re-enable and start the timer
```

> The timed `--for` resume is a transient systemd timer: it does not survive logout or reboot (the distill timer is still enabled, so it comes back at the next login). Use `--indefinite` to stay off across reboots.

If a scheduled run was missed while paused, the timer's `Persistent=true` makes it fire as soon as you resume.

**Restricting by topic, in prose:** `restrict` asks the LLM to translate a free-form restriction into a small patch of literal phrases (plus subreddits/users only when you name them), runs the same safety checks as learning (below), and shows you the diff before saving anything as *pinned* rules — so the distiller never removes them, and `ickbanisher rm <terse>` removes them. Sentence-style stance templates are filtered out rather than saved as keywords. It works by hand even while learning is paused, and bypasses the distill timer. Keep the whole command (prose plus flags) on one shell line: the prompt confirms after the preview, and `--yes` skips the prompt.

```bash
ickbanisher restrict "Restrict posts that involve discussions of generative AI art and crypto scams" --dry-run
```

## How learning stays safe

The LLM may only add plain phrases, subreddits and users, or remove learned phrases. It never writes regexes. Each suggestion must pass these checks:

- A phrase must be at least 4 characters long.
- A phrase is rejected if it matches more than 1% of a list of neutral headlines ([`benign_titles.txt`](src/ickbanisher/data/benign_titles.txt), which you can add to).
- Anything that would hide a post you marked **allow** is rejected.
- Names must be valid Reddit names.

Every change is written as a diff to `~/.local/state/ickbanisher/audit.log`, and `ickbanisher rollback` undoes the last run.

## Privacy and security

- **What goes to the LLM.** Your rules, plus the posts you blocked or allowed: subreddit, author, title, flair, and the first 500 characters of the body. Nothing else leaves your machine.
- **The bridge.** It listens on `127.0.0.1` only. It needs a random token, kept in `~/.config/ickbanisher/token` (mode 600). It rejects requests whose `Host` isn't localhost, which blocks DNS rebinding, and it sends no CORS headers. The token is removed from its logs.
- **Your data.** Everything is kept in `~/.local/state/ickbanisher/`.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| No `×  r/×  u/×` buttons on Reddit | Check that the script is enabled in Violentmonkey. Its version must not read `__ICKB_VERSION__`; if it does, reinstall it from `ickbanisher url`. |
| Violentmonkey shows the script crossed out with a red "!" | Update to the latest version from `ickbanisher url`. |
| Your clicks never reach the bridge | Open the web console (Ctrl+Shift+K or F12) and look for `ickbanisher:` messages. Check that the bridge is running: `systemctl --user status ickbanisher-bridge`. |
| Learning does nothing | It only runs when there are new `×` blocks. Run `ickbanisher distill --dry-run` to see the LLM's answer or the error. |

## Uninstall

```bash
scripts/uninstall.sh            # remove the services and the command
scripts/uninstall.sh --purge    # also delete your rules, events, config and token
```

Then remove the userscript from Violentmonkey.

## Development

```bash
uv run pytest -q                                  # Python tests
node --test tests/matcher.test.mjs                # userscript matching
uvx ruff check . && uvx ruff format --check .
uv run --with playwright tests/e2e_chrome.py      # optional: live test in headless Chrome
```

The live test needs Chrome with Violentmonkey and a Reddit login. It copies your Chrome profile to a private temporary directory, never touches your real rules, deletes the copy afterwards, and clicks only ickbanisher's own buttons.

All Reddit selectors are kept in one `SEL` map at the top of [`ickbanisher.user.js`](src/ickbanisher/data/ickbanisher.user.js). When Reddit changes its markup, that's the place to fix.

## License

[MIT](LICENSE)

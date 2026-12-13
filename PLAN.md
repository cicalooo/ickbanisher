# ickbanisher

**ickbanisher** hides Reddit posts you don't want to see and learns from what you block. It has three decoupled Linux user-space parts:

1. **Userscript** (Violentmonkey, Firefox/Waterfox and Chrome): hides matching posts, comments and search results, and records what you block.
2. **Bridge** (`ickbanisher-bridge.service`): a stdlib-only Python daemon on `127.0.0.1`. It owns `rules.json` and `events.jsonl`.
3. **Distiller** (`ickbanisher-distill.timer`): runs twice a day. It sends new block/allow events to an LLM, through `omp` or any OpenAI-compatible endpoint, and merges the validated result back into the learned rules.

Not supported: `old.reddit.com`, which has a different DOM.

---

## 1. Data flow

```text
Reddit page ──(userscript hides, logs block/allow)──► bridge :47821 ──► ~/.local/state/ickbanisher/
     ▲                                                     │              rules.json, events.jsonl
     └──────────── GET /v1/rules (ETag) ◄──────────────────┘                   ▲
                                                                  distiller (timer) ── omp / openai_compat
```

- `rules.json` is the single source of truth. The bridge reads it on every request (it is small), so nothing ever needs to tell the bridge that rules changed.
- Every write to `rules.json` goes through one `fcntl.flock` on `rules.lock` and an atomic replace. Several things can edit rules: the bridge, the distiller and the CLI.

---

## 2. Userscript (`src/ickbanisher/data/ickbanisher.user.js`)

### Headers
```text
@match        https://www.reddit.com/*
@match        https://sh.reddit.com/*
@run-at       document-start
@grant        GM_xmlhttpRequest
@grant        GM_getValue
@grant        GM_setValue
@grant        GM_registerMenuCommand
@connect      127.0.0.1
@connect      localhost
@downloadURL  http://127.0.0.1:<port>/<token>/ickbanisher.user.js
```
The bridge fills in the port and token when it serves the template. Every `GM_xmlhttpRequest` call passes `anonymous: true` and the `X-Ickbanisher-Token` header. `@connect` is ignored by Violentmonkey but required by Tampermonkey.

### Selector map
All Shreddit selectors live in one `SEL` object at the top of the file, so a Reddit markup change means editing one map. Checked live on 2026-12-13:
- Posts: `article > shreddit-post`. Read `post-title`, `subreddit-prefixed-name`, `author`, `domain` and `permalink` from attributes; read flair (`shreddit-post-flair`) and body (`[slot="text-body"]`) text from the light DOM.
- Comments: `shreddit-comment[author]`. The body is the first `[slot="comment"]` inside it, under `<details>`. The author line is `[slot="commentMeta"]`.
- Search results: `search-telemetry-tracker` wrapping `div[data-testid="sdui-post-unit"]`. The subreddit and title come from the tracker's `data-faceplate-tracking-context` JSON. Search results are filtered only, with no controls.

### Hiding
1. **Before the page draws:** at document-start, inject a `<style>` built from the cached rules. It hides subreddits, users and domains with attribute selectors such as `html:not(.ickb-reveal) article:has(shreddit-post[subreddit-prefixed-name="r/x" i])`. Exact-name rules then never flash on screen.
2. **JS is the source of truth:** a `MutationObserver` on `document.documentElement` checks each added node inside its callback. There is no debounce, which would cause a flash, and it reads attributes only, so no layout work. Any card that `matches(item, rules)` gets the `ickb-hidden` class and a `data-ickb-rule` label. SPA navigation needs no extra hook, because the observer sees every insert.
3. Rules are cached in `GM_setValue` and refreshed with `If-None-Match` on page load. Hiding keeps working while the bridge is down.

Phrase rules match case-insensitively on title, flair and body:
`new RegExp('(?<![\\p{L}\\p{N}_])' + escape(phrase) + '(?![\\p{L}\\p{N}_])', 'iu')`.
Pinned `pattern` rules are built with `new RegExp(pattern, flags)` inside `try`; an invalid pattern is skipped and the script carries on.

### Controls
- On posts, `×`, `r/×` and `u/×` go in the light-DOM `article` wrapper, because `shreddit-post`'s shadow DOM would not render nodes appended inside it. On comments, `u/×` goes in `[slot="commentMeta"]`.
- **Undo + outbox (one mechanism):**
  - A click hides the card or cards at once and pushes the event or rule onto a `GM_setValue` outbox with `due = now + 5s`.
  - A toast offers **Undo**, which removes the item from the outbox and un-hides.
  - A flush loop, which also runs on page load, sends items once they are due.
  - Nothing is lost if the tab closes or the bridge is down, and there is no `undo` event type.
- **Rule drawer** (Alt+Shift+F, also a menu command) is the browser's native `prompt()`. It sends the raw terse string straight to `POST /v1/rules/manual`, not through the outbox, so a typo gets an error toast right away. The response is the new rules, so there is no refetch. Terse rules are parsed only in Python.
- **Reveal mode** (menu command "Show hidden") adds `html.ickb-reveal`. Hidden cards show dimmed, with their rule and an **allow** button, which queues an `allow` event in the outbox.

### Testability
`matches(item, rules)` and the CSS builder are pure functions. When `document` is undefined (Node), the file exports them instead of starting, so `node --test` can test them.

---

## 3. Bridge (`src/ickbanisher/bridge.py`)

`ThreadingHTTPServer` on `127.0.0.1:47821` (port configurable). Standard library only.

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `GET /v1/health` | none | Liveness check and current rules `version` |
| `GET /v1/rules` | token | `rules.json`, with `ETag: "<version>"`; `If-None-Match` returns `304` |
| `POST /v1/events` | token | Appends one `block` or `allow` event as one line in `events.jsonl` |
| `POST /v1/rules/manual` | token | `{"add": "<terse>"}` or `{"rm": "<terse>"}`. Edits `pinned` and returns the new rules |
| `GET /<token>/ickbanisher.user.js` | token in the path | Userscript with port and token filled in. The URL ends in `.user.js`, so Violentmonkey offers to install it and can auto-update from it |

Security:
- **Token:** created on first start with `secrets.token_urlsafe(32)` in `~/.config/ickbanisher/token`, mode `0600`. Compared with `hmac.compare_digest`. A missing or wrong token gets `401`.
- **DNS rebinding:** any request whose `Host` is not `127.0.0.1:<port>` or `localhost:<port>` gets `400`.
- **No CORS headers at all.** `GM_xmlhttpRequest` is not subject to CORS, and leaving the headers off means browsers block cross-origin reads by default.
- **Input validation:** bodies over 64 KB get `400`. `action` must be `block` or `allow`. Text fields are cut to a fixed length (title 300, body snippet 500). Unknown keys are dropped.

---

## 4. Rules (`rules.json`)

`pinned` is written by you, through the userscript or the CLI. `learned` is written only by the distiller, which therefore can never overwrite your own blocks.

```json
{
  "version": 42,
  "updated_at": "2026-12-13T10:00:00Z",
  "pinned": {
    "subreddits": ["example_sub"],
    "users": ["example_user"],
    "domains": ["spamdomain.com"],
    "keywords": [
      { "pattern": "\\bcrypto\\b", "flags": "i" },
      { "phrase": "ai art", "subreddit": "pics" }
    ]
  },
  "learned": {
    "subreddits": [{ "name": "noisy_sub", "reason": "5 blocked posts in 7 days" }],
    "users": [],
    "keywords": [{ "id": "kw_019", "phrase": "ragebait", "reason": "4 blocked drama posts" }]
  }
}
```

- A keyword is `{phrase | pattern + flags, subreddit?, id?, reason?}`. Only `pinned` keywords may use `pattern`, and Python checks it with `re.compile` before saving it.
- Names are stored in lowercase and validated:
  - subreddits: `^[a-z0-9_]{2,21}$`
  - users: `^[a-z0-9_-]{3,20}$`
- `validator.py` is the schema. There is no separate JSON Schema file, because the standard library cannot check one.

**Terse syntax** (drawer and CLI, parsed in `rules.py`):

| Input | Rule |
| --- | --- |
| `r/x` or `s:x` | block subreddit |
| `u/x` or `u:x` | block user |
| `d:example.com` | block domain |
| `k:some phrase` | block a literal phrase, word-bounded and case-insensitive |
| `k:/re/i` | block a regex (pinned only) |
| `r/x:some phrase` | block a phrase only inside r/x |

---

## 5. Distiller (`src/ickbanisher/distill.py`)

### Run
1. Read `events.jsonl` from the byte offset in `cursor.json`, counting only complete lines, up to `max_events_per_run` (default 200). **If there are no new events, exit 0 without calling the LLM.**
2. Build `prompt.md`: current `pinned` and `learned` rules, the new `block` events and the new `allow` events (false positives). Ask for a minimal patch that prefers precise, literal phrases.
3. Call the backend **without holding the lock**. The call takes up to 120 s.
4. Validate the patch (below).
5. Take `flock(rules.lock)`, **re-read** `rules.json`, then:
   - copy the current file to `rules.bak.json`
   - apply the patch to `learned` only
   - delete any learned rule that matches an `allow` post
   - bump `version` and write atomically (`rules.json.tmp` → `os.replace`)
   - append a `difflib` unified diff to `audit.log`
6. Move the cursor forward only after a successful commit. `--dry-run` prints the diff and changes nothing, cursor included.

Re-reading inside the lock means a pin added during the LLM call is never overwritten.

### Patch schema (`src/ickbanisher/data/distill_output.schema.json`)
```json
{ "add_keywords":       [{ "phrase": "…", "subreddit": "…?", "reason": "…" }],
  "remove_keyword_ids": ["kw_019"],
  "add_subreddits":     [{ "name": "…", "reason": "…" }],
  "add_users":          [{ "name": "…", "reason": "…" }] }
```

### Validator (`validator.py`), a trust boundary
- Checks the patch shape and types by hand. Rejects unknown keys and the wrong types.
- Checks names against the name regexes above and phrases for a minimum length of 4 characters.
- Rejects any phrase that matches more than `max_benign_hit_rate` (default 1%) of `data/benign_titles.txt`. That file is a hand-curated corpus of neutral headlines, with no scraped content, and you can extend it.
- Rejects any rule that matches a logged `allow` post.
- Learned rules are literal phrases, so they cannot cause ReDoS and match the same way in Python and JS. There are no regex safety checks to maintain.

### Backends (`backends.py`, two functions)
- **`omp`** (default): uses your existing `omp` provider config, so ickbanisher holds no credentials of its own.
  ```bash
  omp -p --no-tools --no-title --no-session --max-time 120 \
    --output-schema <data/distill_output.schema.json> [--model "$MODEL"] @prompt.md
  ```
  - `cwd` is the state dir, so `omp` does not switch away from `~`.
  - The prompt goes in through `@prompt.md`, never argv, so prompt size is not limited by argv.
  - stdout goes to a temp file, not a pipe, so a leftover worker that keeps the pipe open cannot block the read.
  - It runs `Popen(start_new_session=True)`, then `wait(timeout)`, then `os.killpg(..., SIGTERM)` in `finally`. That kills any background worker `omp` leaves behind, even outside systemd.
  - Exit code `4` (output broke the schema), any other non-zero exit, or a timeout counts as failure, and the cursor stays put.
  - Phase 3 confirms once exactly what `-p --output-schema` prints on stdout.
- **`openai_compat`** (for users without `omp`):
  - `urllib` POST to `{base_url}/chat/completions` with `response_format: {"type": "json_schema"}` (the distill schema), plus `reasoning_effort` when set.
  - `base_url` and `model` are required in config.
  - **One model only:** it requests exactly `model`, with no fallback, and refuses any reply whose `model` field doesn't start with it. Meta's API has no per-key model restriction, so this check is the restriction.
  - The API key comes from the environment variable named by `api_key_env`, otherwise from `~/.config/ickbanisher/env`, which must be `0600`. The key is never stored in `config.toml`.
  - Used for Meta's Muse Ember 1.1: `base_url = "https://api.meta.ai/v1"`, `model = "muse-ember-1.1"`, `reasoning_effort = "medium"`.

---

## 6. Install layout & systemd

Installed with `uv tool install .` (or `pipx install .`). Arch blocks `pip install --user` (PEP 668). Package data is loaded with `importlib.resources`.

| Path | Purpose | Mode |
| --- | --- | --- |
| `~/.local/bin/ickbanisher` | CLI (managed by uv or pipx) | `0755` |
| `~/.config/ickbanisher/config.toml` | Optional: port, backend, model, timeouts, thresholds | `0644` |
| `~/.config/ickbanisher/token` | Bridge token, created on first start | `0600` |
| `~/.config/ickbanisher/env` | Optional: API key for `openai_compat` | `0600` |
| `~/.local/state/ickbanisher/` | `rules.json`, `rules.bak.json`, `rules.lock`, `events.jsonl`, `cursor.json`, `audit.log` | `0700` |
| `~/.config/systemd/user/` | the three units below | `0644` |

**CLI:**
- `ickbanisher bridge`
- `ickbanisher distill [--dry-run]`
- `ickbanisher add <terse>`
- `ickbanisher rm <terse>`
- `ickbanisher list`
- `ickbanisher rollback`: restores only `learned` from `rules.bak.json`, so pins added since are kept
- `ickbanisher url`: prints the userscript install link

Status, logs and schedule use systemd directly, and the README documents:
- `systemctl --user status 'ickbanisher-*'`
- `journalctl --user -u 'ickbanisher-*'`
- `systemctl --user edit ickbanisher-distill.timer`

**Units:**
- `ickbanisher-bridge.service`:
  ```ini
  Type=simple
  ExecStart=%h/.local/bin/ickbanisher bridge
  Restart=on-failure
  RestartSec=3
  Environment=PYTHONUNBUFFERED=1
  WantedBy=default.target
  ```
- `ickbanisher-distill.service`:
  ```ini
  Type=oneshot
  ExecStart=%h/.local/bin/ickbanisher distill
  TimeoutStartSec=180
  Nice=10
  ```
  The default `KillMode=control-group` already kills any leftover `omp` worker when the run ends.
- `ickbanisher-distill.timer`:
  ```ini
  OnCalendar=*-*-* 10,20:00:00
  RandomizedDelaySec=15m
  Persistent=true
  WantedBy=timers.target
  ```

`scripts/install.sh` is idempotent:
- checks for Python 3.11+, `systemctl --user`, and `uv` or `pipx`
- warns if `omp` is missing and the backend is `omp`
- installs the package and copies the units
- runs `daemon-reload` and `enable --now` for the bridge and the timer
- prints `ickbanisher url`

`scripts/uninstall.sh` disables the units, removes them and uninstalls the package. `--purge` also deletes config and state.

---

## 7. Repository layout

```text
ickbanisher/
├── .github/workflows/ci.yml        # ruff, pytest -q, node --check, node --test, shellcheck
├── src/ickbanisher/
│   ├── __init__.py
│   ├── cli.py                      # bridge, distill, add, rm, list, rollback, url
│   ├── config.py                   # XDG paths, tomllib loader, defaults
│   ├── rules.py                    # flock, atomic write, backup/rollback, terse parser
│   ├── bridge.py                   # HTTP server, token + Host checks, userscript serving
│   ├── validator.py                # rules and patch validation, benign-corpus guard
│   ├── distill.py                  # event batching, prompt, patch apply, cursor
│   ├── backends.py                 # run_omp(), run_openai_compat()
│   └── data/
│       ├── ickbanisher.user.js     # userscript template
│       ├── distill_output.schema.json
│       └── benign_titles.txt
├── systemd/                        # the three units
├── scripts/install.sh, uninstall.sh
├── tests/
│   ├── test_rules.py               # terse parser, atomic write, lock race, rollback keeps pins
│   ├── test_validator.py
│   ├── test_bridge.py              # 401, bad Host, 304, body limit
│   ├── test_distill.py             # fake omp: success, exit 4, hangs after printing
│   ├── matcher.test.mjs            # node --test: matches(), CSS builder
│   └── e2e_chrome.py               # opt-in headless Chrome + Violentmonkey test (§8)
├── config.example.toml
├── pyproject.toml                  # no runtime dependencies; ruff + pytest in the dev group
├── CHANGELOG.md
├── LICENSE                         # MIT
└── README.md
```

Releases are git tags `v*`. GitHub's automatic source tarballs are enough for a package with no dependencies, so there is no release workflow.

---

## 8. Automated browser test (`tests/e2e_chrome.py`)

Opt-in and local only (not in CI), because it uses the logged-in Chrome profile. Run it with `uv run --with playwright tests/e2e_chrome.py`. Playwright is never added to `pyproject.toml`, and it drives the system Chrome (`channel="chrome"`), so there is no browser download.

- **Profile copy:**
  - Chrome 136+ refuses remote debugging on the default profile directory, so the test copies `~/.config/google-chrome/{Local State,Default/}` into a `0700` temp dir under `$XDG_RUNTIME_DIR`. That is tmpfs, so cookies never touch disk.
  - It skips `Singleton*`, `Cache`, `Code Cache`, `GPUCache` and `Service Worker/CacheStorage`.
  - It deletes the copy in `finally` and never reads or prints anything inside it.
  - The real Chrome and Violentmonkey are never touched.
- **Launch:**
  - `launch_persistent_context(copy, channel="chrome", headless=True, ignore_default_args=["--disable-extensions"])`.
  - A `--user-agent` flag sets a plain `Chrome/<major>.0.0.0` UA, so Reddit doesn't see "HeadlessChrome".
  - If Reddit shows the copy as logged out, add `--password-store=kwallet6`. The cookie encryption key is in the KDE wallet.
- **Isolation:**
  - The test starts its own bridge with a temp `XDG_CONFIG_HOME` and `XDG_STATE_HOME` on a free port, so real rules and events are never touched.
  - It installs the script into the copied Violentmonkey (2.50, MV3) by opening the install URL and clicking Install on VM's confirm page.
  - If the copy has "Allow User Scripts" switched off, the test fails with that message.
- **Assertions:** DOM only, with no screenshots.
  - Read a live post's subreddit and a title word on `r/popular`, add them as rules through the bridge, reload, then assert that exactly those cards have `ickb-hidden` and `display: none`.
  - `×` with no Undo leaves one `block` line in `events.jsonl` after 5 s. Undo leaves none.
  - Reveal mode shows the hidden cards, and **allow** writes an `allow` event.
  - The Alt+Shift+F drawer adds a pinned rule.
  - Pages covered: Home, Popular, a subreddit, search and a comment thread (block a commenter).
- **Real-account safety:**
  - The test clicks only `ickb-` controls and never Reddit's own (vote, join, hide, report, comment).
  - If Reddit serves a bot challenge, the test stops and reports it.

---

## 9. Build phases

1. **Core: config, rules store, validator, bridge.**
   - Done when `pytest -q` passes, covering: `401` without a token, `400` on a bad `Host`, `304` on a matching ETag, body limit, terse parser, and the lock race, where a pin added during a simulated distill survives.
2. **Userscript.**
   - Selector map, CSS pre-hide, observer, controls, outbox/undo, drawer, reveal mode.
   - Done when `node --test` passes and `tests/e2e_chrome.py` passes on every page in §8.
3. **Distiller and backends.**
   - `distill [--dry-run]`, `rollback`, the `omp` and `openai_compat` backends.
   - Confirm once what `omp -p --output-schema` prints on stdout.
   - Done when `test_distill.py` passes with a fake `omp`: success, exit 4, and a process that hangs after printing JSON (the group gets killed and the run ends within the timeout).
4. **Installer, units, CI.**
   - `install.sh` and `uninstall.sh`, then run `systemd-analyze --user verify systemd/*`.
   - Done when the bridge is active, the timer shows up in `systemctl --user list-timers`, and CI is green.
5. **Manual acceptance in Waterfox/Firefox (by you).**
   - Requires Firefox 121+ for `:has()`.
   - Install the script from `ickbanisher url`, then go through the §8 checklist by hand.
   - Then let one timer run happen and check `audit.log`.
   - v1 ships after this passes.

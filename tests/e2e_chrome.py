#!/usr/bin/env python3
"""Opt-in end-to-end test: the real userscript in headless Chrome + Violentmonkey on live Reddit.

    uv run --with playwright tests/e2e_chrome.py

- Chrome refuses automation on its default profile directory, so this copies
  ~/.config/google-chrome (Local State + Default, minus caches) into a 0700 dir on tmpfs
  ($XDG_RUNTIME_DIR) and deletes it at the end. Nothing in the copy is read or printed.
- The bridge runs in-process with temp XDG dirs, so your real rules and events are untouched.
- Only ickbanisher's own controls are clicked, never Reddit's. No screenshots: checks read the DOM.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from ickbanisher import bridge, config

CHROME = Path.home() / ".config/google-chrome"
VM_ID = "jinjaccalgkegednnccohejagnlnfdag"  # Violentmonkey in the Chrome Web Store
SKIP = shutil.ignore_patterns(
    "Singleton*", "Cache", "Code Cache", "GPUCache", "CacheStorage", "ScriptCache"
)
UNDO_WAIT_MS = 6500  # the userscript sends queued actions 5 s after a click
REDDIT = "https://www.reddit.com"

ITEMS_JS = """() => {
  const out = [];
  for (const p of document.querySelectorAll('shreddit-post')) {
    const card = p.closest('article') || p;
    out.push({kind: 'post', sub: (p.getAttribute('subreddit-prefixed-name') || '').slice(2).toLowerCase(),
      author: (p.getAttribute('author') || '').toLowerCase(), title: p.getAttribute('post-title') || '',
      permalink: p.getAttribute('permalink') || '', comments: +(p.getAttribute('comment-count') || 0),
      hidden: card.classList.contains('ickb-hidden'), display: getComputedStyle(card).display,
      rule: card.dataset.ickbRule || '', bar: !!card.querySelector(':scope > .ickb-bar')});
  }
  for (const u of document.querySelectorAll('[data-testid="sdui-post-unit"]')) {
    const card = u.closest('search-telemetry-tracker') || u;
    let ctx = {};
    try { ctx = JSON.parse(card.getAttribute('data-faceplate-tracking-context') || '{}'); } catch {}
    out.push({kind: 'search', sub: (ctx.subreddit?.name || '').toLowerCase(), author: '',
      title: ctx.post?.title || '', hidden: card.classList.contains('ickb-hidden'),
      display: getComputedStyle(card).display, rule: card.dataset.ickbRule || '', bar: true});
  }
  return out;
}"""


class Run:
    def __init__(self):
        self.failures = []

    def check(self, ok: bool, name: str, detail: str = "") -> bool:
        print(f"{'PASS' if ok else 'FAIL'}  {name}{'  -- ' + detail if detail and not ok else ''}")
        if not ok:
            self.failures.append(name)
        return ok


def word_rx(word: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + re.escape(word) + r"(?!\w)", re.IGNORECASE)


def start_bridge(work: Path):
    os.environ["XDG_CONFIG_HOME"] = str(work / "config")
    os.environ["XDG_STATE_HOME"] = str(work / "state")
    cfg = config.load()
    cfg["port"] = 0
    bridge.Handler.log_message = lambda *args: None  # keep the test output readable
    srv = bridge.make_server(cfg)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def post_rule(srv, text: str) -> None:
    port = srv.server_address[1]
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/rules/manual",
        json.dumps({"add": text}).encode(),
        {"X-Ickbanisher-Token": srv.token, "Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=5).read()


def state_file(srv, name: str) -> str:
    path = srv.cfg["state_dir"] / name
    return path.read_text() if path.exists() else ""


def launch(pw, profile: Path):
    """Launch Chrome on the profile copy, twice: on a fresh copy Chrome starts no extensions
    until the second launch. The first launch also gives the UA to fix ("HeadlessChrome" reads
    as a bot to Reddit)."""
    opts = {
        "channel": "chrome",
        "headless": True,
        "ignore_default_args": ["--disable-extensions"],
        "viewport": {"width": 1280, "height": 1200},
    }
    ctx = pw.chromium.launch_persistent_context(str(profile), **opts)
    ua = ctx.pages[0].evaluate("navigator.userAgent").replace("HeadlessChrome", "Chrome")
    ctx.close()
    return pw.chromium.launch_persistent_context(str(profile), args=[f"--user-agent={ua}"], **opts)


def install_userscript(ctx, srv, run: Run) -> bool:
    url = f"http://127.0.0.1:{srv.server_address[1]}/{srv.token}/ickbanisher.user.js"
    page = ctx.new_page()
    confirm = None
    # Violentmonkey's MV3 service worker can miss the first link right after launch: retry.
    for _attempt in range(3):
        try:
            page.goto(url, wait_until="commit", timeout=15000)
        except PlaywrightError as e:  # Violentmonkey may abort the navigation to open its page
            print(f"      install link navigation: {e.message.splitlines()[0]}")
        for _ in range(20):
            confirm = next(
                (p for p in ctx.pages if p.url.startswith(f"chrome-extension://{VM_ID}/")), None
            )
            if confirm:
                break
            page.wait_for_timeout(500)
        if confirm:
            break
    if not run.check(confirm is not None, "Violentmonkey opens its install page"):
        return False
    confirm.wait_for_load_state()
    button = confirm.get_by_role(
        "button", name=re.compile(r"^\s*(install|confirm|reinstall)", re.IGNORECASE)
    )
    try:
        button.first.click(timeout=10000)
    except PlaywrightError as e:
        names = confirm.eval_on_selector_all("button", "bs => bs.map(b => b.textContent.trim())")
        return run.check(False, "click Install", f"{e.__class__.__name__}; buttons: {names}")
    confirm.wait_for_timeout(1500)
    run.check(True, "click Install")
    return True


def load(page, path: str, run: Run, need: str = "shreddit-post") -> list[dict]:
    page.goto(REDDIT + path, wait_until="domcontentloaded")
    try:
        page.wait_for_selector(need, state="attached", timeout=20000)  # may be hidden by us
        page.wait_for_selector("#ickb-style", state="attached", timeout=10000)
    except PlaywrightError:
        run.check(False, f"load {path}", f"no {need} or userscript not running (challenge page?)")
        return []
    page.wait_for_timeout(2500)  # let lazy content and the bridge round-trip settle
    return page.evaluate(ITEMS_JS)


def expect_hidden(items, sub: str, word: str, run: Run, name: str, users=()) -> None:
    rx = word_rx(word)
    wrong = []
    for it in items:
        want = it["sub"] == sub or bool(rx.search(it["title"])) or it["author"] in users
        hidden = it["hidden"] and it["display"] == "none"
        if want != hidden:
            wrong.append(
                f"{'should hide' if want else 'should show'} r/{it['sub']}: {it['title'][:50]!r}"
            )
    run.check(bool(items) and not wrong, name, f"{len(items)} items; " + "; ".join(wrong[:3]))


def scenarios(page, srv, run: Run) -> None:
    items = load(page, "/r/popular/", run)
    if not run.check(
        len(items) >= 5, "popular feed loads with the userscript", f"{len(items)} posts"
    ):
        return
    run.check(all(i["bar"] for i in items), "every feed post gets controls")
    run.check(not any(i["hidden"] for i in items), "nothing hidden with empty rules")

    # Rules from live content: the first post's subreddit, and a word from another sub's title.
    target = items[0]["sub"]
    others = [i for i in items if i["sub"] != target]
    words = sorted(
        {w for i in others for w in re.findall(r"[A-Za-z]{6,}", i["title"])}, key=len, reverse=True
    )
    word = words[0].lower()
    post_rule(srv, f"r/{target}")
    post_rule(srv, f"k:{word}")
    print(f"      rules: r/{target}, k:{word}")
    items = load(page, "/r/popular/", run)
    expect_hidden(items, target, word, run, "popular: exactly the matching posts are hidden")
    style = page.evaluate("document.getElementById('ickb-style').textContent")
    run.check(f'r/{target}"' in style, "CSS pre-hide rule present for the blocked subreddit")

    # x without undo -> one block event after the undo window.
    visible = [i for i in items if not i["hidden"]]

    def card(item):  # pinned by permalink: a :not(.ickb-hidden) locator would move on
        return page.locator(f'article:has(> shreddit-post[permalink="{item["permalink"]}"])')

    first, title = card(visible[0]), visible[0]["title"]
    first.locator(".ickb-block").click()
    run.check("ickb-hidden" in (first.get_attribute("class") or ""), "x hides the post at once")
    page.wait_for_timeout(UNDO_WAIT_MS)
    events = [json.loads(line) for line in state_file(srv, "events.jsonl").splitlines()]
    run.check(
        len(events) == 1 and events[0]["action"] == "block" and events[0].get("title") == title,
        "x logs one block event after 5 s",
        f"events: {[e['action'] for e in events]}",
    )

    # x then Undo -> no event.
    second = card(visible[1])
    second.locator(".ickb-block").click()
    page.locator("#ickb-toast .ickb-undo").click()
    run.check(
        "ickb-hidden" not in (second.get_attribute("class") or ""), "Undo shows the post again"
    )
    page.wait_for_timeout(UNDO_WAIT_MS)
    count = len(state_file(srv, "events.jsonl").splitlines())
    run.check(count == 1, "Undo sends nothing", f"{count} events")

    # Reveal mode -> hidden posts visible with an allow button -> allow event.
    page.evaluate("document.documentElement.classList.add('ickb-reveal')")
    revealed = page.locator("article.ickb-hidden[data-ickb-rule]:not([data-ickb-rule='you'])")
    if run.check(revealed.count() > 0, "reveal mode shows hidden posts", "none hidden by a rule"):
        rule = revealed.first.get_attribute("data-ickb-rule")
        run.check(revealed.first.is_visible(), "a revealed post is visible")
        revealed.first.locator(".ickb-allow").click()
        page.wait_for_timeout(UNDO_WAIT_MS)
        last = json.loads(state_file(srv, "events.jsonl").splitlines()[-1])
        run.check(
            last["action"] == "allow" and last.get("rule") == rule,
            "allow logs an allow event with its rule",
            str(last),
        )
    page.evaluate("document.documentElement.classList.remove('ickb-reveal')")

    # Alt+Shift+F -> prompt -> pinned rule.
    page.once("dialog", lambda d: d.accept("u:ickb_e2e_test"))
    page.keyboard.press("Alt+Shift+F")
    page.wait_for_timeout(2000)
    pinned = json.loads(state_file(srv, "rules.json"))["pinned"]
    run.check("ickb_e2e_test" in pinned["users"], "Alt+Shift+F adds a rule")

    # The other pages.
    expect_hidden(load(page, "/", run), target, word, run, "home: matching posts hidden")
    sub = next((i["sub"] for i in visible if i["sub"] != target), "mademesmile")
    expect_hidden(
        load(page, f"/r/{sub}/", run), target, word, run, f"r/{sub}: matching posts hidden"
    )
    results = load(page, f"/search/?q={word}", run, need='[data-testid="sdui-post-unit"]')
    expect_hidden(results, target, word, run, f"search '{word}': matching results hidden")
    run.check(any(i["hidden"] for i in results), "search: at least one result hidden")

    # Comment thread: u/x on a commenter hides all their comments and pins the user.
    thread = max((i for i in visible if i["permalink"]), key=lambda i: i["comments"])
    page.goto(REDDIT + thread["permalink"], wait_until="domcontentloaded")
    try:
        page.wait_for_selector("shreddit-comment[author] .ickb-bar", timeout=20000)
    except PlaywrightError:
        run.check(False, "comments get controls", thread["permalink"])
        return
    run.check(True, "comments get controls")
    comment = page.locator("shreddit-comment[author]:has(.ickb-user)").first
    author = (comment.get_attribute("author") or "").lower()
    comment.locator(".ickb-user").first.click()
    shown = page.evaluate(
        """(a) => [...document.querySelectorAll('shreddit-comment')].filter(c =>
             (c.getAttribute('author') || '').toLowerCase() === a && getComputedStyle(c).display !== 'none').length""",
        author,
    )
    run.check(shown == 0, f"u/x hides every comment by the author ({shown} still shown)")
    page.wait_for_timeout(UNDO_WAIT_MS)
    pinned = json.loads(state_file(srv, "rules.json"))["pinned"]
    run.check(author in pinned["users"], "u/x pins the user after 5 s")


def main() -> int:
    run = Run()
    work = Path(tempfile.mkdtemp(prefix="ickb-e2e-", dir=os.environ.get("XDG_RUNTIME_DIR")))
    try:
        profile = work / "chrome"
        profile.mkdir()
        shutil.copy2(CHROME / "Local State", profile / "Local State")
        shutil.copytree(CHROME / "Default", profile / "Default", ignore=SKIP, symlinks=True)
        srv = start_bridge(work)
        with sync_playwright() as pw:
            ctx = launch(pw, profile)
            print(f"      bridge on port {srv.server_address[1]}")
            if install_userscript(ctx, srv, run):
                scenarios(ctx.new_page(), srv, run)
            ctx.close()
        srv.shutdown()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"\n{'OK' if not run.failures else 'FAILED: ' + ', '.join(run.failures)}")
    return 1 if run.failures else 0


if __name__ == "__main__":
    sys.exit(main())

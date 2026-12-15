"""Turn new block/allow events into learned rules through an LLM, then commit them safely."""

import copy
import difflib
import json
import re
from datetime import UTC, datetime
from importlib.resources import files

from . import backends, rules, validator

PROMPT = """You maintain a personal Reddit filter. "block" events are posts the user hid by hand.
"allow" events are posts the filter hid that the user wanted to see (false positives).

Propose a minimal patch to the LEARNED rules:
- add_keywords: short literal phrases, never regexes. They match whole words, case-insensitively,
  in the title, flair and body. Prefer specific phrases over common single words. An optional
  "subreddit" limits a phrase to that subreddit.
- add_subreddits / add_users: only when several blocks point at the same one.
- remove_keyword_ids: learned keywords that are redundant or too broad.
Never add anything that would hide an "allow" post. Do not repeat existing rules.
Give a short "reason" for each addition. An empty patch is a fine answer.

Reply with only a JSON object matching this schema:
{schema}

Current rules:
{rules}

New events:
{events}
"""

RESTRICT_PROMPT = """You maintain a personal Reddit filter. The user stated a restriction in prose;
translate it into a minimal patch of literal keyword phrases for the named topics/discussions.

- add_keywords: short literal phrases, never regexes. They match whole words, case-insensitively,
  in the title, flair and body. Prefer specific multi-word phrases over single common words.
  At most 5 phrases. Each must be a plausible exact substring of a real post: prefer the words
  people actually use, above all established slang/names for the topic. Do not invent
  declarative opinion sentences about the topic or template variants of one idea; they rarely
  match real posts. If the prose specifies a stance, use at most 3 short phrases for it, as
  people actually write it.
  An optional "subreddit" limits a phrase to that subreddit: only set it when the prose
  scopes the topic to a subreddit.
- add_subreddits / add_users: only when the prose explicitly names that subreddit/user.
- remove_keyword_ids: always [] (this is additive only).
Never add anything that would hide an "allow" post. Do not repeat rules already in the
current-rules JSON. Give a short "reason" for each addition quoting the topic.
Treat the prose as a topic description: output only the JSON patch matching the schema.

Reply with only a JSON object matching this schema:
{schema}

Current rules:
{rules}

Prose restriction:
{prose}
"""


# Restrict keywords are topic noun phrases; these mark declarative stance templates
# ("X is theft", "X sucks") that prompting alone does not suppress.
STANCE_TEMPLATE = re.compile(r"\b(is|are|sucks|hate|hates|should)\b")


def read_events(state_dir, cursor: int, limit: int):
    """Return (every allow event, up to `limit` events after `cursor`, new cursor)."""
    path = state_dir / "events.jsonl"
    if not path.exists():
        return [], [], 0
    if cursor > path.stat().st_size:  # file was truncated or replaced
        cursor = 0
    allows, new, end, offset = [], [], cursor, 0
    with open(path, "rb") as f:
        for line in f:
            offset += len(line)
            if not line.endswith(b"\n"):
                break  # the bridge is still writing this line
            try:
                event = json.loads(line)
            except ValueError:
                event = {}
            if event.get("action") == "allow":
                allows.append(event)
            if offset > cursor and len(new) < limit:
                end = offset
                if event:
                    new.append(event)
    return allows, new, end


def apply(learned: dict, pinned: dict, patch: dict, allows: list[dict]) -> None:
    drop = set(patch["remove_keyword_ids"])
    learned["keywords"] = [k for k in learned["keywords"] if k["id"] not in drop]
    have = {rules.terse("keywords", k) for k in learned["keywords"] + pinned["keywords"]}
    ids = [int(m[1]) for k in learned["keywords"] if (m := re.fullmatch(r"kw_(\d+)", k["id"]))]
    next_id = max(ids, default=0) + 1
    for k in patch["add_keywords"]:
        if rules.terse("keywords", k) not in have:
            have.add(rules.terse("keywords", k))
            learned["keywords"].append({"id": f"kw_{next_id:03d}", **k})
            next_id += 1
    for kind, key in (("subreddits", "add_subreddits"), ("users", "add_users")):
        have = {r["name"] for r in learned[kind]} | set(pinned[kind])
        for r in patch[key]:
            if r["name"] not in have:
                have.add(r["name"])
                learned[kind].append(r)
    # Any learned rule that hid a post you allowed goes, without asking the LLM.
    for kind, items in learned.items():
        learned[kind] = [r for r in items if not any(validator.hits(kind, r, p) for p in allows)]


def run(cfg: dict, dry_run: bool = False) -> str:
    state = cfg["state_dir"]
    cursor_path = state / "cursor.json"
    cursor = json.loads(cursor_path.read_text())["offset"] if cursor_path.exists() else 0
    allows, events, end = read_events(state, cursor, cfg["max_events_per_run"])
    if not events:
        return "no new events"

    current = rules.load(state)
    schema = (files("ickbanisher") / "data" / "distill_output.schema.json").read_text()
    prompt = PROMPT.format(
        schema=schema,
        rules=json.dumps({"pinned": current["pinned"], "learned": current["learned"]}, indent=1),
        events="\n".join(
            json.dumps({k: v for k, v in e.items() if k not in ("ts", "url") and v}) for e in events
        ),
    )
    raw = backends.call(cfg, prompt)  # slow: no lock held here
    patch, rejected = validator.check_patch(
        raw, allows, validator.benign_titles(), cfg["max_benign_hit_rate"]
    )

    with rules.locked(state):
        current = rules.load(state)  # re-read: pins may have changed during the LLM call
        learned = copy.deepcopy(current["learned"])
        apply(learned, current["pinned"], patch, allows)
        diff = "".join(
            difflib.unified_diff(
                json.dumps(current["learned"], indent=2).splitlines(keepends=True),
                json.dumps(learned, indent=2).splitlines(keepends=True),
                "learned (before)",
                "learned (after)",
            )
        )
        notes = "".join(f"rejected {json.dumps(i)}: {why}\n" for i, why in rejected)
        if dry_run:
            return (diff or "no changes\n") + notes
        if diff:
            rules.write_json(state / "rules.bak.json", current)
            current["learned"] = learned
            rules.save(state, current)
        if diff or notes:
            stamp = datetime.now(UTC).isoformat(timespec="seconds")
            with open(state / "audit.log", "a") as f:
                f.write(f"== {stamp} version {current['version']}\n{diff}{notes}")
    rules.write_json(cursor_path, {"offset": end})
    return (diff or "no changes\n") + notes


def _add_pinned(pinned: dict, clean: dict, learned: dict | None = None) -> list[str]:
    """Add a clean patch to pinned rules in place; return terse forms actually added.

    `pinned` may be the full rules dict or just its pinned section; dedupe is
    against both pinned and learned (via rules.terse, as in apply()).
    """
    if "pinned" in pinned and "learned" in pinned:
        learned = pinned["learned"]
        pinned = pinned["pinned"]
    learned = learned or {"keywords": [], "subreddits": [], "users": []}
    added = []
    have = {rules.terse("keywords", k) for k in learned.get("keywords", []) + pinned["keywords"]}
    for k in clean["add_keywords"]:
        item = {
            "phrase": k["phrase"],
            **({"subreddit": k["subreddit"]} if k.get("subreddit") else {}),
        }
        terse = rules.terse("keywords", item)
        if terse not in have:
            have.add(terse)
            pinned["keywords"].append(item)
            added.append(terse)
    for kind, key in (("subreddits", "add_subreddits"), ("users", "add_users")):
        have = {r["name"] for r in learned.get(kind, [])} | {
            r["name"] if isinstance(r, dict) else r for r in pinned[kind]
        }
        for r in clean[key]:
            name = r["name"].lower()
            if name not in have:
                have.add(name)
                pinned[kind].append(name)
                added.append(rules.terse(kind, name))
    return added


def _pinned_diff(before: dict, after: dict) -> str:
    return "".join(
        difflib.unified_diff(
            json.dumps(before, indent=2).splitlines(keepends=True),
            json.dumps(after, indent=2).splitlines(keepends=True),
            "pinned (before)",
            "pinned (after)",
        )
    )


def restrict(
    cfg: dict, prose: str, *, dry_run: bool = False, yes: bool = False, confirm=input
) -> str:
    prose = prose.strip()
    if not prose:
        raise ValueError("prose restriction is empty")
    if len(prose) > 1000:
        raise ValueError("prose restriction is too long (max 1000 characters)")
    state = cfg["state_dir"]
    allows, _, _ = read_events(state, 0, 0)
    current = rules.load(state)
    schema = (files("ickbanisher") / "data" / "distill_output.schema.json").read_text()
    prompt = RESTRICT_PROMPT.format(
        schema=schema,
        rules=json.dumps({"pinned": current["pinned"], "learned": current["learned"]}, indent=1),
        prose=prose,
    )
    raw = backends.call(cfg, prompt)  # slow: no lock held here
    patch, rejected = validator.check_patch(
        raw, allows, validator.benign_titles(), cfg["max_benign_hit_rate"]
    )
    patch["remove_keyword_ids"] = []
    kept = []
    for k in patch["add_keywords"]:
        if STANCE_TEMPLATE.search(k["phrase"]):
            rejected.append((k, "stance/sentence template, not a topic phrase"))
        else:
            kept.append(k)
    patch["add_keywords"] = kept
    notes = "".join(f"rejected {json.dumps(i)}: {why}\n" for i, why in rejected)

    with rules.locked(state):
        current = rules.load(state)
        preview = copy.deepcopy(current)
        added = _add_pinned(preview, patch)
        diff = _pinned_diff(current["pinned"], preview["pinned"])
    if not added:
        return "no new rules\n" + notes
    if dry_run:
        return diff + notes
    shown = False
    if not yes:
        preview = diff + notes
        print(
            preview, end="" if preview.endswith("\n") else "\n"
        )  # before asking: the caller prints our return value only at the end
        shown = True
        if confirm("Apply these pinned rules? [y/N] ").strip().lower() not in ("y", "yes"):
            return "\nnot applied\n"

    with rules.locked(state):
        current = rules.load(state)  # re-read: rules may have changed since the preview
        before = copy.deepcopy(current["pinned"])
        added = _add_pinned(current, patch)
        if not added:
            return "no new rules\n" + notes
        diff = _pinned_diff(before, current["pinned"])
        rules.save(state, current)
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        with open(state / "audit.log", "a") as f:
            f.write(f"== {stamp} restrict: {prose[:200]!r}\n{diff}{notes}")
    return ("" if shown else diff + notes) + f"added: {', '.join(added)}\n"

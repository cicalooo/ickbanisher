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

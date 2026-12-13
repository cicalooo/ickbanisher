"""rules.json: locking, atomic writes, rollback and the terse rule syntax."""

import copy
import fcntl
import json
import os
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SUB = re.compile(r"[a-z0-9_]{2,21}")
USER = re.compile(r"[a-z0-9_-]{3,20}")
DOMAIN = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")

EMPTY = {
    "version": 0,
    "updated_at": None,
    "pinned": {"subreddits": [], "users": [], "domains": [], "keywords": []},
    "learned": {"subreddits": [], "users": [], "keywords": []},
}


def load(state_dir: Path) -> dict:
    path = state_dir / "rules.json"
    return json.loads(path.read_text()) if path.exists() else copy.deepcopy(EMPTY)


def write_json(path: Path, data) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@contextmanager
def locked(state_dir: Path):
    """Exclusive lock shared by the bridge, the distiller and the CLI."""
    with open(state_dir / "rules.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def save(state_dir: Path, rules: dict) -> None:
    """Bump the version and write. The caller must hold locked()."""
    rules["version"] += 1
    rules["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    write_json(state_dir / "rules.json", rules)


def update(state_dir: Path, change) -> dict:
    """Load, apply change(rules), save, all under the lock. Returns the new rules."""
    with locked(state_dir):
        rules = load(state_dir)
        change(rules)
        save(state_dir, rules)
        return rules


def rollback(state_dir: Path) -> dict:
    """Restore only `learned` from the last pre-distill backup, keeping current pins."""
    with locked(state_dir):
        backup = json.loads((state_dir / "rules.bak.json").read_text())
        rules = load(state_dir)
        rules["learned"] = backup["learned"]
        save(state_dir, rules)
        return rules


def _name(text: str, rx: re.Pattern) -> str:
    name = text.strip().lower()
    if not rx.fullmatch(name):
        raise ValueError(f"invalid name: {text!r}")
    return name


def _phrase(text: str) -> str:
    phrase = " ".join(text.lower().split())
    if not 1 <= len(phrase) <= 100:
        raise ValueError("a phrase must be 1-100 characters")
    return phrase


def parse(text: str) -> tuple[str, object]:
    """Terse rule -> (rule list name, item). Raises ValueError on bad input."""
    t = text.strip()
    if m := re.fullmatch(r"k:/(.+)/([a-z]*)", t):
        if set(m[2]) - set("imsu"):
            raise ValueError("regex flags may only be i, m, s, u")
        try:
            re.compile(m[1])
        except re.error as e:
            raise ValueError(f"invalid regex: {e}") from None
        return "keywords", {"pattern": m[1], "flags": m[2]}
    if m := re.fullmatch(r"k:(.+)", t):
        return "keywords", {"phrase": _phrase(m[1])}
    if m := re.fullmatch(r"r/([^:]+):(.+)", t):
        return "keywords", {"phrase": _phrase(m[2]), "subreddit": _name(m[1], SUB)}
    if m := re.fullmatch(r"(?:r/|s:)(.+)", t):
        return "subreddits", _name(m[1], SUB)
    if m := re.fullmatch(r"u[/:](.+)", t):
        return "users", _name(m[1], USER)
    if m := re.fullmatch(r"d:(.+)", t):
        return "domains", _name(m[1].removeprefix("www."), DOMAIN)
    raise ValueError(f"unknown rule syntax: {text!r} (try r/x, u/x, d:x, k:phrase, k:/re/i)")


def terse(kind: str, item) -> str:
    """Inverse of parse(), for listing. Accepts pinned items and learned dicts."""
    if kind == "subreddits":
        return "r/" + (item["name"] if isinstance(item, dict) else item)
    if kind == "users":
        return "u/" + (item["name"] if isinstance(item, dict) else item)
    if kind == "domains":
        return "d:" + item
    if "pattern" in item:
        return f"k:/{item['pattern']}/{item.get('flags', '')}"
    if item.get("subreddit"):
        return f"r/{item['subreddit']}:{item['phrase']}"
    return "k:" + item["phrase"]


def add(rules: dict, text: str) -> None:
    kind, item = parse(text)
    if item not in rules["pinned"][kind]:
        rules["pinned"][kind].append(item)


def remove(rules: dict, text: str) -> None:
    """Remove a rule from pinned and, if the same rule was learned, from learned too."""
    kind, item = parse(text)
    pinned, learned = rules["pinned"][kind], rules["learned"].get(kind, [])
    keep = [r for r in learned if terse(kind, r) != terse(kind, item)]
    if item not in pinned and len(keep) == len(learned):
        raise ValueError(f"no such rule: {text}")
    if item in pinned:
        pinned.remove(item)
    if kind in rules["learned"]:
        rules["learned"][kind] = keep

"""Checks on LLM output before it can touch rules.json. This is a trust boundary."""

import re
from importlib.resources import files

from .rules import SUB, USER

PATCH_KEYS = {"add_keywords", "remove_keyword_ids", "add_subreddits", "add_users"}
MIN_PHRASE = 4


def benign_titles() -> list[str]:
    text = (files("ickbanisher") / "data" / "benign_titles.txt").read_text()
    return [line for line in text.splitlines() if line.strip()]


def phrase_rx(phrase: str) -> re.Pattern:
    """Same match as the userscript: whole words, case-insensitive."""
    return re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", re.IGNORECASE)


def hits(kind: str, rule: dict, post: dict) -> bool:
    """Would this learned rule hide this logged post?"""
    if kind == "subreddits":
        return post.get("subreddit") == rule["name"]
    if kind == "users":
        return post.get("author") == rule["name"]
    if rule.get("subreddit") and rule["subreddit"] != post.get("subreddit"):
        return False
    text = "\n".join(post.get(k) or "" for k in ("title", "flair", "body"))
    return bool(phrase_rx(rule["phrase"]).search(text))


def _items(patch: dict, key: str) -> list:
    value = patch.get(key, [])
    if not isinstance(value, list):
        raise TypeError(f"{key} must be a list")
    return value


def _text(item: dict, key: str, limit: int) -> str:
    value = item.get(key) or ""
    if not isinstance(value, str):
        raise TypeError(f"{key} must be a string")
    return " ".join(value.split())[:limit]


def check_patch(patch, allows: list[dict], benign: list[str], max_rate: float):
    """Return (clean patch, [(item, why rejected)]). Raises ValueError/TypeError if malformed."""
    if not isinstance(patch, dict) or set(patch) - PATCH_KEYS:
        raise ValueError(f"patch must be an object with only these keys: {sorted(PATCH_KEYS)}")
    clean = {key: [] for key in PATCH_KEYS}
    rejected = []

    for item in _items(patch, "add_keywords"):
        try:
            phrase = _text(item, "phrase", 100).lower()
            sub = _text(item, "subreddit", 30).lower().removeprefix("r/")
            rule = {"phrase": phrase, **({"subreddit": sub} if sub else {})}
            rule["reason"] = _text(item, "reason", 200)
        except (AttributeError, TypeError) as e:
            rejected.append((item, f"malformed: {e}"))
            continue
        rate = sum(bool(phrase_rx(phrase).search(t)) for t in benign) / max(len(benign), 1)
        if len(phrase) < MIN_PHRASE:
            rejected.append((item, f"phrase shorter than {MIN_PHRASE} characters"))
        elif sub and not SUB.fullmatch(sub):
            rejected.append((item, "invalid subreddit"))
        elif rate > max_rate:
            rejected.append((item, f"matches {rate:.0%} of benign titles"))
        elif any(hits("keywords", rule, p) for p in allows):
            rejected.append((item, "matches a post you allowed"))
        else:
            clean["add_keywords"].append(rule)

    for kind, key, rx, prefix in (
        ("subreddits", "add_subreddits", SUB, "r/"),
        ("users", "add_users", USER, "u/"),
    ):
        for item in _items(patch, key):
            try:
                rule = {
                    "name": _text(item, "name", 30).lower().removeprefix(prefix),
                    "reason": _text(item, "reason", 200),
                }
            except (AttributeError, TypeError) as e:
                rejected.append((item, f"malformed: {e}"))
                continue
            if not rx.fullmatch(rule["name"]):
                rejected.append((item, "invalid name"))
            elif any(hits(kind, rule, p) for p in allows):
                rejected.append((item, "matches a post you allowed"))
            else:
                clean[key].append(rule)

    clean["remove_keyword_ids"] = [
        i for i in _items(patch, "remove_keyword_ids") if isinstance(i, str)
    ]
    return clean, rejected

import json

import pytest

from ickbanisher import rules


@pytest.mark.parametrize(
    "text, expected",
    [
        ("r/Pics", ("subreddits", "pics")),
        ("s:pics", ("subreddits", "pics")),
        ("u/Some_User", ("users", "some_user")),
        ("u:bot-name", ("users", "bot-name")),
        ("d:www.Spam.com", ("domains", "spam.com")),
        ("k:  AI   Art ", ("keywords", {"phrase": "ai art"})),
        ("k:/\\bcrypto\\b/i", ("keywords", {"pattern": "\\bcrypto\\b", "flags": "i"})),
        ("r/pics:ai art", ("keywords", {"phrase": "ai art", "subreddit": "pics"})),
    ],
)
def test_parse(text, expected):
    assert rules.parse(text) == expected
    assert rules.parse(rules.terse(*expected)) == expected  # list output round-trips into rm


@pytest.mark.parametrize("text", ["r/", "r/has space", "u/x", "d:nodot", "k:/(/", "k:/a/g", "zzz"])
def test_parse_rejects(text):
    with pytest.raises(ValueError):
        rules.parse(text)


def test_add_remove_and_learned_removal():
    r = json.loads(json.dumps(rules.EMPTY))
    rules.add(r, "r/pics")
    rules.add(r, "r/pics")
    assert r["pinned"]["subreddits"] == ["pics"]
    r["learned"]["keywords"].append({"id": "kw_001", "phrase": "drama", "reason": "x"})
    rules.remove(r, "k:drama")
    assert r["learned"]["keywords"] == []
    rules.remove(r, "r/pics")
    assert r["pinned"]["subreddits"] == []
    assert "domains" not in r["learned"]
    with pytest.raises(ValueError):
        rules.remove(r, "r/pics")


def test_update_is_atomic_and_versioned(cfg):
    state = cfg["state_dir"]
    rules.update(state, lambda r: rules.add(r, "u/someone"))
    assert rules.load(state)["version"] == 1
    assert not list(state.glob("*.tmp"))


def test_rollback_keeps_pins(cfg):
    state = cfg["state_dir"]
    old = rules.update(state, lambda r: r["learned"]["users"].append({"name": "old", "reason": ""}))
    rules.write_json(state / "rules.bak.json", old)
    rules.update(state, lambda r: r["learned"]["users"].append({"name": "new", "reason": ""}))
    rules.update(state, lambda r: rules.add(r, "r/pinnedlater"))
    restored = rules.rollback(state)
    assert [u["name"] for u in restored["learned"]["users"]] == ["old"]
    assert restored["pinned"]["subreddits"] == ["pinnedlater"]

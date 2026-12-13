import pytest

from ickbanisher import validator

BENIGN = ["My cat learned a new trick", "Homemade bread recipe", "The garden in spring"]


def check(patch, allows=()):
    return validator.check_patch(patch, list(allows), BENIGN, 0.01)


def test_accepts_good_patch():
    clean, rejected = check(
        {
            "add_keywords": [{"phrase": "Rage Bait", "reason": "drama"}],
            "add_subreddits": [{"name": "r/NoisySub", "reason": "5 blocks"}],
            "add_users": [{"name": "u/bot_1", "reason": "spam"}],
            "remove_keyword_ids": ["kw_001", 7],
        }
    )
    assert rejected == []
    assert clean["add_keywords"] == [{"phrase": "rage bait", "reason": "drama"}]
    assert clean["add_subreddits"] == [{"name": "noisysub", "reason": "5 blocks"}]
    assert clean["add_users"] == [{"name": "bot_1", "reason": "spam"}]
    assert clean["remove_keyword_ids"] == ["kw_001"]


def test_rejects_short_broad_and_allowed():
    clean, rejected = check(
        {
            "add_keywords": [
                {"phrase": "cat", "reason": ""},  # too short
                {"phrase": "bread", "reason": ""},  # matches a benign title
                {"phrase": "election", "reason": ""},  # matches an allowed post
                {"phrase": "good phrase", "subreddit": "bad sub!", "reason": ""},
                "not an object",
            ],
            "add_users": [{"name": "x", "reason": ""}],
        },
        allows=[{"action": "allow", "title": "Local election results", "subreddit": "news"}],
    )
    assert clean["add_keywords"] == [] and clean["add_users"] == []
    assert len(rejected) == 6


@pytest.mark.parametrize("patch", [[], "x", {"add_keywords": "x"}, {"merge_rules": []}])
def test_rejects_malformed_patch(patch):
    with pytest.raises((ValueError, TypeError)):
        check(patch)


def test_shipped_benign_corpus_loads():
    assert len(validator.benign_titles()) > 100

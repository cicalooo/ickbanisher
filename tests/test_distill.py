import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from ickbanisher import backends, cli, distill, rules

PATCH = {
    "add_keywords": [{"phrase": "rage bait", "reason": "drama posts"}],
    "remove_keyword_ids": [],
    "add_subreddits": [],
    "add_users": [{"name": "spambot", "reason": "spam"}],
}

FAKE_OMP = """#!/usr/bin/env python3
import os, subprocess, sys, time
assert "@prompt.md" in sys.argv and os.path.exists("prompt.md")
mode = os.environ["FAKE_OMP"]
if mode == "exit4":
    sys.exit(4)
if mode == "hang":
    time.sleep(60)
print("some text before the JSON " + os.environ["FAKE_PATCH"], flush=True)
if mode == "linger":  # a leftover worker that keeps stdout open, as omp sometimes does
    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open("worker.pid", "w").write(str(worker.pid))
"""


def log(cfg, *events):
    with open(cfg["state_dir"] / "events.jsonl", "a") as f:
        f.writelines(json.dumps(e) + "\n" for e in events)


def gone(pid: int) -> bool:
    for _ in range(40):
        stat = Path(f"/proc/{pid}/stat")
        if not stat.exists() or stat.read_text().split()[2] == "Z":
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def fake_omp(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "omp").write_text(FAKE_OMP)
    (bin_dir / "omp").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_PATCH", json.dumps(PATCH))
    return lambda mode: monkeypatch.setenv("FAKE_OMP", mode)


def test_omp_success(cfg, fake_omp):
    fake_omp("ok")
    assert backends.run_omp(cfg, "prompt") == PATCH


def test_omp_schema_failure(cfg, fake_omp):
    fake_omp("exit4")
    with pytest.raises(RuntimeError, match="exit 4"):
        backends.run_omp(cfg, "prompt")


def test_omp_leftover_worker_is_killed(cfg, fake_omp):
    fake_omp("linger")
    start = time.monotonic()
    assert backends.run_omp(cfg, "prompt") == PATCH
    assert time.monotonic() - start < 5  # did not wait for the worker
    assert gone(int((cfg["state_dir"] / "worker.pid").read_text()))


def test_omp_timeout(cfg, fake_omp, monkeypatch):
    fake_omp("hang")
    cfg["timeout"] = 1
    monkeypatch.setattr(backends, "GRACE", 0)
    with pytest.raises(RuntimeError, match="did not finish"):
        backends.run_omp(cfg, "prompt")


def fake_backend(monkeypatch, patch=PATCH, during=None):
    calls = []

    def call(cfg, prompt):
        calls.append(prompt)
        if during:
            during(cfg)
        return patch

    monkeypatch.setattr(backends, "call", call)
    return calls


def test_no_events_skips_llm(cfg, monkeypatch):
    calls = fake_backend(monkeypatch)
    assert distill.run(cfg) == "no new events"
    assert calls == []


def test_run_commits_and_advances_cursor(cfg, monkeypatch):
    calls = fake_backend(monkeypatch)
    log(cfg, {"action": "block", "title": "Outrageous drama again", "subreddit": "news"})
    distill.run(cfg)
    state = cfg["state_dir"]
    learned = rules.load(state)["learned"]
    assert learned["keywords"] == [{"id": "kw_001", "phrase": "rage bait", "reason": "drama posts"}]
    assert learned["users"] == [{"name": "spambot", "reason": "spam"}]
    assert (state / "rules.bak.json").exists() and (state / "audit.log").exists()
    assert distill.run(cfg) == "no new events" and len(calls) == 1


def test_dry_run_writes_nothing(cfg, monkeypatch):
    fake_backend(monkeypatch)
    log(cfg, {"action": "block", "title": "x"})
    assert "+" in distill.run(cfg, dry_run=True)
    assert not (cfg["state_dir"] / "rules.json").exists()
    assert not (cfg["state_dir"] / "cursor.json").exists()


RESTRICT_PATCH = {
    "add_keywords": [{"phrase": "ai art", "reason": "generative AI art"}],
    "remove_keyword_ids": [],
    "add_subreddits": [],
    "add_users": [],
}
PROSE = "Restrict posts that involve discussions of generative AI art"


def _patch(**kw):
    return {
        **RESTRICT_PATCH,
        "add_keywords": [dict(k) for k in RESTRICT_PATCH["add_keywords"]],
        **kw,
    }


def test_restrict_dry_run_writes_nothing(cfg, monkeypatch):
    fake_backend(monkeypatch, patch=_patch())
    out = distill.restrict(cfg, PROSE, dry_run=True)
    assert "ai art" in out
    assert rules.load(cfg["state_dir"])["version"] == 0
    assert not (cfg["state_dir"] / "audit.log").exists()


def test_restrict_apply_yes_pins_keyword(cfg, monkeypatch):
    fake_backend(monkeypatch, patch=_patch())
    out = distill.restrict(cfg, PROSE, yes=True)
    state = rules.load(cfg["state_dir"])
    assert state["pinned"]["keywords"] == [{"phrase": "ai art"}]
    assert state["learned"] == {"subreddits": [], "users": [], "keywords": []}
    assert "k:ai art" in out
    assert "restrict:" in (cfg["state_dir"] / "audit.log").read_text()


def test_restrict_declined_confirm_writes_nothing(cfg, monkeypatch, capsys):
    fake_backend(monkeypatch, patch=_patch())
    out = distill.restrict(cfg, PROSE, confirm=lambda _: "n")
    assert "pinned (after)" in capsys.readouterr().out  # preview shown before the prompt
    assert out == "\nnot applied\n"
    assert rules.load(cfg["state_dir"])["pinned"]["keywords"] == []


def test_restrict_confirm_yes_shows_diff_once(cfg, monkeypatch, capsys):
    fake_backend(monkeypatch, patch=_patch())
    out = distill.restrict(cfg, PROSE, confirm=lambda _: "y")
    printed = capsys.readouterr().out
    assert printed.count("pinned (after)") == 1 and '"ai art"' in printed
    assert out == "added: k:ai art\n"
    assert rules.load(cfg["state_dir"])["pinned"]["keywords"] == [{"phrase": "ai art"}]


def test_restrict_strips_removals(cfg, monkeypatch):
    state = cfg["state_dir"]
    seeded = {"id": "kw_001", "phrase": "old phrase", "reason": "x"}
    rules.update(state, lambda r: r["learned"]["keywords"].append(seeded))
    fake_backend(monkeypatch, patch=_patch(remove_keyword_ids=["kw_001"]))
    distill.restrict(cfg, PROSE, yes=True)
    assert rules.load(state)["learned"]["keywords"] == [seeded]


def test_restrict_rejection_surfaces_and_skips_confirm(cfg, monkeypatch):
    fake_backend(monkeypatch, patch=_patch(add_keywords=[{"phrase": "ai", "reason": "x"}]))
    asked = []
    out = distill.restrict(cfg, PROSE, confirm=lambda p: asked.append(p) or "y")
    assert "phrase shorter than 4 characters" in out
    assert asked == []
    assert rules.load(cfg["state_dir"])["version"] == 0


def test_restrict_empty_prose_never_calls_backend(cfg, monkeypatch):
    calls = fake_backend(monkeypatch, patch=_patch())
    with pytest.raises(ValueError, match="empty"):
        distill.restrict(cfg, "  ")
    with pytest.raises(ValueError, match="too long"):
        distill.restrict(cfg, "x" * 1001)
    assert calls == []


def test_restrict_duplicate_is_no_new_rules(cfg, monkeypatch):
    state = cfg["state_dir"]
    rules.update(state, lambda r: rules.add(r, "k:ai art"))
    version = rules.load(state)["version"]
    fake_backend(monkeypatch, patch=_patch())
    asked = []
    out = distill.restrict(cfg, PROSE, confirm=lambda p: asked.append(p) or "y")
    assert out.startswith("no new rules\n")
    assert asked == []
    assert rules.load(state)["version"] == version


def test_restrict_filters_stance_templates(cfg, monkeypatch):
    fake_backend(
        monkeypatch,
        patch=_patch(
            add_keywords=[
                {"phrase": "ai slop", "reason": "x"},
                {"phrase": "ai art is theft", "reason": "x"},
                {"phrase": "ai art sucks", "reason": "x"},
            ]
        ),
    )
    out = distill.restrict(cfg, PROSE, yes=True)
    assert rules.load(cfg["state_dir"])["pinned"]["keywords"] == [{"phrase": "ai slop"}]
    assert out.count("stance/sentence template") == 2
    assert "added: k:ai slop" in out


def test_restrict_subreddit_scoped_keyword(cfg, monkeypatch):
    fake_backend(
        monkeypatch,
        patch=_patch(add_keywords=[{"phrase": "ai art", "subreddit": "news", "reason": "x"}]),
    )
    out = distill.restrict(cfg, PROSE, yes=True)
    assert rules.load(cfg["state_dir"])["pinned"]["keywords"] == [
        {"phrase": "ai art", "subreddit": "news"}
    ]
    assert "r/news:ai art" in out


def test_restrict_cli_wiring(cfg, monkeypatch):
    fake_backend(monkeypatch, patch=_patch())
    cli.main(["restrict", PROSE, "--yes"])
    assert rules.load(cfg["state_dir"])["pinned"]["keywords"] == [{"phrase": "ai art"}]


def test_pin_added_during_llm_call_survives(cfg, monkeypatch):
    fake_backend(
        monkeypatch,
        during=lambda c: rules.update(c["state_dir"], lambda r: rules.add(r, "r/pinned")),
    )
    log(cfg, {"action": "block", "title": "x"})
    distill.run(cfg)
    final = rules.load(cfg["state_dir"])
    assert final["pinned"]["subreddits"] == ["pinned"]
    assert final["learned"]["users"] == [{"name": "spambot", "reason": "spam"}]


def test_allow_removes_learned_rule_and_blocks_new_one(cfg, monkeypatch):
    state = cfg["state_dir"]
    rules.update(
        state, lambda r: r["learned"]["keywords"].append({"id": "kw_009", "phrase": "election"})
    )
    fake_backend(monkeypatch)
    log(cfg, {"action": "allow", "title": "Rage bait election coverage", "rule": "k:election"})
    distill.run(cfg)
    phrases = [k["phrase"] for k in rules.load(state)["learned"]["keywords"]]
    assert phrases == []  # kw_009 removed by the allow; "rage bait" rejected by it
    assert "matches a post you allowed" in (state / "audit.log").read_text()


def test_backend_failure_keeps_cursor(cfg, monkeypatch):
    def boom(cfg, prompt):
        raise RuntimeError("down")

    monkeypatch.setattr(backends, "call", boom)
    log(cfg, {"action": "block", "title": "x"})
    with pytest.raises(RuntimeError):
        distill.run(cfg)
    assert not (cfg["state_dir"] / "cursor.json").exists()


def test_partial_last_line_is_left_for_next_run(cfg):
    log(cfg, {"action": "block", "title": "done"})
    with open(cfg["state_dir"] / "events.jsonl", "a") as f:
        f.write('{"action": "block", "ti')
    _, new, end = distill.read_events(cfg["state_dir"], 0, 10)
    assert [e["title"] for e in new] == ["done"]
    assert end == len(json.dumps({"action": "block", "title": "done"})) + 1


class FakeAPI(BaseHTTPRequestHandler):
    """Stands in for an OpenAI-compatible endpoint such as https://api.meta.ai/v1."""

    reply_model = "muse-ember-1.1"
    outage = False
    seen: ClassVar[dict] = {}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeAPI.seen = {"auth": self.headers.get("Authorization"), "body": body}
        if FakeAPI.outage:  # what api.meta.ai sent on 2026-12-14
            page = b'<!DOCTYPE html>\n<html lang="en" id="facebook"><head><title>Error</title>'
            self.send_response(503)
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        msg = {"content": json.dumps(PATCH)}
        out = json.dumps({"model": FakeAPI.reply_model, "choices": [{"message": msg}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


@pytest.fixture
def api(cfg, monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), FakeAPI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.delenv("ICKB_TEST_KEY", raising=False)
    cfg.update(
        backend="openai_compat",
        base_url=f"http://127.0.0.1:{srv.server_address[1]}/v1",
        model="muse-ember-1.1",
        api_key_env="ICKB_TEST_KEY",
        reasoning_effort="medium",
    )
    cfg["config_dir"].mkdir(parents=True, exist_ok=True)
    yield cfg
    srv.shutdown()
    srv.server_close()


def key_file(cfg, mode=0o600):
    path = cfg["config_dir"] / "env"
    path.write_text('ICKB_TEST_KEY="LLM_test"\n')
    path.chmod(mode)


def test_openai_compat_sends_exactly_the_model_and_the_key_file(api):
    key_file(api)
    assert backends.call(api, "prompt") == PATCH
    body = FakeAPI.seen["body"]
    assert FakeAPI.seen["auth"] == "Bearer LLM_test"
    assert body["model"] == "muse-ember-1.1" and body["reasoning_effort"] == "medium"
    assert body["response_format"]["type"] == "json_schema"


def test_openai_compat_refuses_another_model(api, monkeypatch):
    monkeypatch.setattr(FakeAPI, "reply_model", "some-other-model")
    with pytest.raises(RuntimeError, match="asked for model muse-ember-1.1"):
        backends.call(api, "prompt")


def test_openai_compat_outage_is_reported_without_html(api, monkeypatch):
    monkeypatch.setattr(FakeAPI, "outage", True)
    with pytest.raises(RuntimeError, match="returned 503") as e:
        backends.call(api, "prompt")
    assert "<" not in str(e.value) and "usually temporary" in str(e.value)


def test_key_file_must_be_private(api):
    key_file(api, mode=0o644)
    with pytest.raises(RuntimeError, match="chmod 600"):
        backends.call(api, "prompt")


def test_key_file_without_name_line_fails_without_echoing_it(api):
    path = api["config_dir"] / "env"
    path.write_text("LLM_bare_secret\n")
    path.chmod(0o600)
    with pytest.raises(RuntimeError) as err:
        backends.call(api, "prompt")
    assert "ICKB_TEST_KEY=" in str(err.value) and "LLM_bare_secret" not in str(err.value)

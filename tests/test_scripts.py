"""pause.sh/start.sh against a stub systemctl/systemd-run: assert the unit commands, touch no real units."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).parent.parent


def run_script(tmp_path, name, *args):
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    for tool in ("systemctl", "systemd-run"):
        fake = stub / tool
        fake.write_text(f'#!/usr/bin/env bash\necho "{tool} $*" >> "$ICK_STUB_LOG"\n')
        fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{stub}:{os.environ['PATH']}", "ICK_STUB_LOG": str(log)}
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / name), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, log.read_text() if log.exists() else ""


def test_pause_stops_timer_and_inflight_run(tmp_path):
    result, calls = run_script(tmp_path, "pause.sh")
    assert result.returncode == 0, result.stderr
    assert "systemctl --user stop ickbanisher-distill.timer" in calls
    assert "systemctl --user stop ickbanisher-distill.service" in calls
    assert "disable" not in calls and "systemd-run" not in calls
    assert "ickbanisher-bridge" not in calls  # bridge keeps hiding/logging


def test_pause_indefinite_disables_timer(tmp_path):
    result, calls = run_script(tmp_path, "pause.sh", "--indefinite")
    assert result.returncode == 0, result.stderr
    assert "systemctl --user disable --now ickbanisher-distill.timer" in calls
    assert "systemd-run" not in calls


def test_pause_for_schedules_timed_resume(tmp_path):
    result, calls = run_script(tmp_path, "pause.sh", "--for", "2h")
    assert result.returncode == 0, result.stderr
    assert "systemctl --user stop ickbanisher-distill.timer" in calls
    assert "--on-active=2h" in calls
    assert str(ROOT / "scripts" / "start.sh") in calls


def test_start_enables_timer_and_cancels_timed_resume(tmp_path):
    result, calls = run_script(tmp_path, "start.sh")
    assert result.returncode == 0, result.stderr
    assert "systemctl --user stop ickbanisher-unpause.timer" in calls
    assert "systemctl --user enable --now ickbanisher-distill.timer" in calls
    assert "Learning resumed" in result.stdout


def test_pause_rejects_conflicting_or_missing_args(tmp_path):
    for args in (("--indefinite", "--for", "2h"), ("--for",), ("--for", "banana"), ("--bogus",)):
        result, _ = run_script(tmp_path, "pause.sh", *args)
        assert result.returncode == 2, args

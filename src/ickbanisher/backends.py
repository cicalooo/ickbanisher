"""LLM backends. Each takes a prompt and returns the parsed JSON patch."""

import json
import os
import signal
import subprocess
import tempfile
import urllib.error
import urllib.request
from importlib.resources import as_file, files

GRACE = 10  # seconds past --max-time before we stop waiting for omp


def parse_json(text: str):
    # shortcut: takes the outermost {...} so bare or fenced JSON both work. Muse Ember via
    # openai_compat returns bare JSON (checked 2026-12-13); omp's stdout is still unconfirmed.
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in backend output")
    return json.loads(text[start : end + 1])


def run_omp(cfg: dict, prompt: str):
    state = cfg["state_dir"]
    (state / "prompt.md").write_text(prompt)
    schema = files("ickbanisher") / "data" / "distill_output.schema.json"
    with as_file(schema) as schema_path, tempfile.TemporaryFile() as out:
        cmd = ["omp", "-p", "--no-tools", "--no-title", "--no-session"]
        cmd += ["--max-time", str(cfg["timeout"]), "--output-schema", str(schema_path)]
        if cfg["model"]:
            cmd += ["--model", cfg["model"]]
        cmd += ["@prompt.md", "Follow the instructions in prompt.md."]
        # stdout goes to a file, not a pipe: a leftover omp worker holding the pipe open
        # cannot block us, and killpg below removes it.
        proc = subprocess.Popen(
            cmd, cwd=state, stdin=subprocess.DEVNULL, stdout=out, start_new_session=True
        )
        try:
            code = proc.wait(timeout=cfg["timeout"] + GRACE)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"omp did not finish within {cfg['timeout'] + GRACE}s") from None
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if code == 4:
            raise RuntimeError("omp output did not match the schema (exit 4)")
        if code:
            raise RuntimeError(f"omp exited with code {code}")
        out.seek(0)
        return parse_json(out.read().decode())


def api_key(cfg: dict) -> str:
    """The key from the environment, else from the NAME=key line in ~/.config/ickbanisher/env,
    so manual CLI runs and the timer use the same key."""
    name = cfg["api_key_env"]
    if os.environ.get(name):
        return os.environ[name]
    path = cfg["config_dir"] / "env"
    if not path.exists():
        return ""
    if path.stat().st_mode & 0o077:
        raise RuntimeError(f"{path} holds an API key and must be private: chmod 600 {path}")
    for line in path.read_text().splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == name:
            return v.strip().strip("\"'")
    # Never echo the file: a bare key on a line without "=" would end up in logs.
    raise RuntimeError(f"{path} has no {name}=... line (contents not shown)")


def run_openai_compat(cfg: dict, prompt: str):
    if not cfg["base_url"] or not cfg["model"]:
        raise RuntimeError("backend openai_compat needs base_url and model in config.toml")
    headers = {"Content-Type": "application/json"}
    if key := api_key(cfg):
        headers["Authorization"] = f"Bearer {key}"
    schema = json.loads((files("ickbanisher") / "data" / "distill_output.schema.json").read_text())
    body = {
        "model": cfg["model"],  # exactly this model: there is no fallback to any other
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "ickbanisher_patch", "schema": schema},
        },
    }
    if cfg["reasoning_effort"]:
        body["reasoning_effort"] = cfg["reasoning_effort"]
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    req = urllib.request.Request(url, json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(req, timeout=cfg["timeout"]) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        if detail.lstrip().startswith("<"):  # an edge proxy's HTML error page: no useful text
            detail = f"{e.reason} (HTML error page)"
        if e.code >= 500:
            detail += ". A server-side error, usually temporary; your blocks stay queued"
        raise RuntimeError(f"{url} returned {e.code}: {detail}")
    # A gateway or provider could answer with a different model: refuse anything but ours.
    if not str(data.get("model", "")).startswith(cfg["model"]):
        raise RuntimeError(f"asked for model {cfg['model']}, got {data.get('model')!r}; ignored")
    return parse_json(data["choices"][0]["message"]["content"])


def call(cfg: dict, prompt: str):
    backends = {"omp": run_omp, "openai_compat": run_openai_compat}
    if cfg["backend"] not in backends:
        raise RuntimeError(f"unknown backend {cfg['backend']!r}; use omp or openai_compat")
    return backends[cfg["backend"]](cfg, prompt)

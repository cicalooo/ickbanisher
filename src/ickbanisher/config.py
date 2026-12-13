"""XDG paths, config.toml and the bridge token."""

import os
import secrets
import tomllib
from pathlib import Path

DEFAULTS = {
    "port": 47821,
    "backend": "omp",  # or "openai_compat"
    "model": "",  # omp: empty means omp's own default
    "timeout": 120,  # seconds per LLM call
    "max_events_per_run": 200,
    "max_benign_hit_rate": 0.01,
    "base_url": "",  # openai_compat only, e.g. http://localhost:11434/v1
    "api_key_env": "OPENAI_API_KEY",  # openai_compat only: env var holding the key
    "reasoning_effort": "",  # openai_compat only: sent as reasoning_effort when set
}


def _xdg(var: str, fallback: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / fallback) / "ickbanisher"


def load() -> dict:
    cfg = dict(DEFAULTS)
    cfg["config_dir"] = _xdg("XDG_CONFIG_HOME", ".config")
    cfg["state_dir"] = _xdg("XDG_STATE_HOME", ".local/state")
    path = cfg["config_dir"] / "config.toml"
    if path.exists():
        user = tomllib.loads(path.read_text())
        if unknown := set(user) - set(DEFAULTS):
            raise ValueError(f"unknown keys in {path}: {', '.join(sorted(unknown))}")
        cfg.update(user)
    cfg["state_dir"].mkdir(parents=True, exist_ok=True, mode=0o700)
    return cfg


def token(cfg: dict) -> str:
    """Return the bridge token, creating it (mode 0600) on first use."""
    path = cfg["config_dir"] / "token"
    if not path.exists():
        cfg["config_dir"].mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(32))
        except FileExistsError:  # another process created it first
            pass
    return path.read_text().strip()

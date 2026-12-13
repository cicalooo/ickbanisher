import pytest

from ickbanisher import config


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """Config with XDG dirs pointed at a temp dir, so tests never touch real state."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return config.load()

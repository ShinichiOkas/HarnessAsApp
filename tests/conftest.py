"""Pytest configuration ensuring complete isolation from user home (~/.comp-apps) and desktop windows."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_comp_env(tmp_path, monkeypatch):
    home = tmp_path / "comp_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COMP_APP_HOME", str(home))
    monkeypatch.setenv("COMP_APP_UI", "headless")
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "no_models"))  # never the 250 MB of this computer
    monkeypatch.delenv("COMP_APP_DATA_DIR", raising=False)
    monkeypatch.delenv("COMP_APP_WORKSPACE", raising=False)
    return home

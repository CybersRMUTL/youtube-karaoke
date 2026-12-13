"""Shared test setup."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _settings_in_tmp(tmp_path, monkeypatch):
    """Settings a test saves (EQ, line style, cache size...) go to a temporary file, never
    the real .cache/settings.json. A test may point it elsewhere itself."""
    monkeypatch.setattr("app.youtube_service._SETTINGS_PATH", tmp_path / "settings.json")

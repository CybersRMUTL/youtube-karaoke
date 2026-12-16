"""Shared test setup."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _settings_in_tmp(tmp_path, monkeypatch):
    """Settings a test saves (EQ, line style, cache size...) go to a temporary file, never
    the real .cache/settings.json. A test may point it elsewhere itself."""
    monkeypatch.setattr("app.youtube_service._SETTINGS_PATH", tmp_path / "settings.json")


@pytest.fixture(autouse=True)
def _machine_files_in_tmp(tmp_path, monkeypatch):
    """The kept queue and the remembered-device key go to temporary files too."""
    from app import main as app_main

    monkeypatch.setattr(app_main, "ROOM_PATH", tmp_path / "room.json")
    monkeypatch.setattr("app.auth.REMEMBER_KEY_PATH", tmp_path / "host_remember.key")
    monkeypatch.setattr("app.auth.PIN_PATH", tmp_path / "host_pin")
    monkeypatch.setattr("app.auth.SESSION_KEY_PATH", tmp_path / "host_session.key")
    monkeypatch.setattr("app.auth._HOST_PIN", None)
    monkeypatch.setattr("app.auth._SECRET_KEY", None)
    yield
    app_main.state._room_path = None
    app_main.state._room_saved = None

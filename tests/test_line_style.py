"""Lyric line style (Control > ซับ): alternate by default, saved across restarts."""
from __future__ import annotations

import asyncio
import json

from app import youtube_service as ys
from app.state_manager import KaraokeStateManager


def test_line_style_defaults_to_alternate_and_is_saved(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    state = KaraokeStateManager()
    assert state.lyrics["line_style"] == "alternate"

    snap = asyncio.run(state.update_lyrics(line_style="slide"))
    assert snap["lyrics"]["line_style"] == "slide"
    assert json.loads(path.read_text(encoding="utf-8"))["lyric_line_style"] == "slide"
    assert KaraokeStateManager().lyrics["line_style"] == "slide"  # after a restart

    asyncio.run(state.update_lyrics(line_style="sideways"))  # unknown: ignored
    assert state.lyrics["line_style"] == "slide"


def test_unknown_saved_style_falls_back_to_alternate(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lyric_line_style": "zoom"}), encoding="utf-8")
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    assert KaraokeStateManager().lyrics["line_style"] == "alternate"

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


def test_eq_and_profiles_survive_a_restart(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    state = KaraokeStateManager()
    asyncio.run(state.update_audio_fx(eq_preset="custom", eq_bands=[2, 0, -3, 1, 5]))
    asyncio.run(state.save_eq_profile("เสียงร้องชัด"))
    pid = state.eq_profiles[0]["id"]

    again = KaraokeStateManager()
    assert again.eq_profiles == [{"id": pid, "name": "เสียงร้องชัด", "bands": [2.0, 0.0, -3.0, 1.0, 5.0]}]
    assert again.audio_fx["eq_preset"] == f"profile:{pid}"
    assert again.audio_fx["eq_bands"] == [2.0, 0.0, -3.0, 1.0, 5.0]


def test_eq_profiles_are_capped(tmp_path, monkeypatch):
    import pytest

    from app.state_manager import EQ_PROFILES_MAX

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    state = KaraokeStateManager()
    for i in range(EQ_PROFILES_MAX):
        asyncio.run(state.save_eq_profile(f"p{i}"))
    with pytest.raises(ValueError):
        asyncio.run(state.save_eq_profile("one too many"))


def test_lyric_lead_defaults_is_clamped_and_saved(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    state = KaraokeStateManager()
    assert state.lyrics["lead_ms"] == 500

    snap = asyncio.run(state.update_lyrics(lead_ms=650))
    assert snap["lyrics"]["lead_ms"] == 650
    assert json.loads(path.read_text(encoding="utf-8"))["lyric_lead_ms"] == 650
    assert KaraokeStateManager().lyrics["lead_ms"] == 650  # after a restart

    asyncio.run(state.update_lyrics(lead_ms=9000))
    assert state.lyrics["lead_ms"] == 1500
    asyncio.run(state.update_lyrics(offset_ms=1000))  # the per-song offset leaves it alone
    assert state.lyrics["lead_ms"] == 1500


def test_bad_saved_lyric_lead_falls_back_to_default(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lyric_lead_ms": "soon"}), encoding="utf-8")
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    assert KaraokeStateManager().lyrics["lead_ms"] == 500


def test_lyric_size_defaults_to_karaoke_size_and_is_saved(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    state = KaraokeStateManager()
    assert state.lyrics["font_scale"] == 2.0  # twice the first size, as on karaoke screens

    snap = asyncio.run(state.update_lyrics(font_scale=2.3000000000000003))  # 2.2 + 0.1
    assert snap["lyrics"]["font_scale"] == 2.3
    assert json.loads(path.read_text(encoding="utf-8"))["lyric_font_scale"] == 2.3
    assert KaraokeStateManager().lyrics["font_scale"] == 2.3  # after a restart

    asyncio.run(state.update_lyrics(font_scale=9.0))
    assert state.lyrics["font_scale"] == 3.0  # held to the largest
    asyncio.run(state.update_lyrics(font_scale=0.2))
    assert state.lyrics["font_scale"] == 1.0  # and the smallest


def test_lyric_size_from_control(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.auth import get_host_pin
    from app.main import app, state

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    host = TestClient(app)
    assert host.post("/api/lyrics", json={"font_scale": 2.5}).status_code == 401
    assert host.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 200
    assert host.post("/api/lyrics", json={"font_scale": 2.5}).json()["lyrics"]["font_scale"] == 2.5
    assert host.post("/api/lyrics", json={"font_scale": 1}).json()["lyrics"]["font_scale"] == 1.0
    assert host.post("/api/lyrics", json={"font_scale": 3.5}).status_code == 422
    asyncio.run(state.update_lyrics(font_scale=2.0))


def test_lyric_band_colour_and_opacity_are_saved(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    state = KaraokeStateManager()
    assert (state.lyrics["band_color"], state.lyrics["band_opacity"]) == ("#121216", 86)  # as before

    snap = asyncio.run(state.update_lyrics(band_color="#1A3B8C", band_opacity=40))
    assert (snap["lyrics"]["band_color"], snap["lyrics"]["band_opacity"]) == ("#1a3b8c", 40)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert (saved["lyric_band_color"], saved["lyric_band_opacity"]) == ("#1a3b8c", 40)
    again = KaraokeStateManager()  # after a restart
    assert (again.lyrics["band_color"], again.lyrics["band_opacity"]) == ("#1a3b8c", 40)

    asyncio.run(state.update_lyrics(band_color="red", band_opacity=250))  # bad colour: ignored
    assert (state.lyrics["band_color"], state.lyrics["band_opacity"]) == ("#1a3b8c", 100)


def test_bad_saved_band_falls_back_to_the_old_band(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lyric_band_color": "blue", "lyric_band_opacity": "half"}), encoding="utf-8")
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    lyr = KaraokeStateManager().lyrics
    assert (lyr["band_color"], lyr["band_opacity"]) == ("#121216", 86)


def test_lyric_band_from_control(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.auth import get_host_pin
    from app.main import app, state

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    host = TestClient(app)
    assert host.post("/api/lyrics", json={"band_opacity": 0}).status_code == 401
    assert host.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 200
    lyr = host.post("/api/lyrics", json={"band_color": "#000000", "band_opacity": 0}).json()["lyrics"]
    assert (lyr["band_color"], lyr["band_opacity"]) == ("#000000", 0)
    assert host.post("/api/lyrics", json={"band_color": "black"}).status_code == 422
    assert host.post("/api/lyrics", json={"band_opacity": 101}).status_code == 422
    asyncio.run(state.update_lyrics(band_color="#121216", band_opacity=86))


def test_lyric_look_defaults_to_band_and_is_saved(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(ys, "_SETTINGS_PATH", path)
    state = KaraokeStateManager()
    assert state.lyrics["look"] == "band"

    snap = asyncio.run(state.update_lyrics(look="classic"))
    assert snap["lyrics"]["look"] == "classic"
    assert json.loads(path.read_text(encoding="utf-8"))["lyric_look"] == "classic"
    assert KaraokeStateManager().lyrics["look"] == "classic"  # after a restart

    asyncio.run(state.update_lyrics(look="neon"))  # unknown: ignored
    assert state.lyrics["look"] == "classic"
    path.write_text(json.dumps({"lyric_look": "neon"}), encoding="utf-8")
    assert KaraokeStateManager().lyrics["look"] == "band"


def test_lyric_look_from_control(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.auth import get_host_pin
    from app.main import app, state

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    host = TestClient(app)
    assert host.post("/api/lyrics", json={"look": "classic"}).status_code == 401
    assert host.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 200
    assert host.post("/api/lyrics", json={"look": "classic"}).json()["lyrics"]["look"] == "classic"
    assert host.post("/api/lyrics", json={"look": "neon"}).status_code == 422
    html = host.get("/control").text
    assert 'id="lyric-look"' in html and 'value="classic"' in html
    asyncio.run(state.update_lyrics(look="band"))

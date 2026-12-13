"""Song cache in Control > ตั้งค่า > ระบบ: limit, usage, song list, delete."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import ai_vocal_service as ai
from app import main as app_main
from app import youtube_service as ys
from app.auth import get_host_pin
from app.main import app, state

A, B, C = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"


@pytest.fixture(autouse=True)
def _cache_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(ai, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(app_main.library, "path", tmp_path / "library.json")
    monkeypatch.setattr(app_main.library, "_songs", None)
    monkeypatch.delenv("KARAOKE_CACHE_GB", raising=False)
    state.current_song = None
    state.queue.clear()
    # A: video + separated vocals + timing; B: video only; C: leftovers without a video.
    (tmp_path / f"{A}.mp4").write_bytes(b"v" * 3000)
    (tmp_path / f"{A}.video.json").write_text(json.dumps({"height": 1080}))
    (tmp_path / f"{A}.vocal20.json").write_text("x" * 100)
    (tmp_path / f"{A}.ctc.npy").write_bytes(b"c" * 200)
    (tmp_path / f"{A}.ai").mkdir()
    (tmp_path / f"{A}.ai" / "chunk_000.flac").write_bytes(b"f" * 500)
    (tmp_path / f"{B}.mp4").write_bytes(b"v" * 1000)
    (tmp_path / f"{C}.vocal.json").write_text("y" * 50)
    (tmp_path / "settings.json").write_text("{}")
    (tmp_path / "library.json").write_text(
        json.dumps({A: {"title": "เพลงเอ", "channel": "ช่อง", "last_played": 100.0, "plays": 3}})
    )
    yield


def _host() -> TestClient:
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 200
    return c


def test_status_lists_every_song_with_its_size():
    d = _host().get("/api/system/cache").json()
    assert d["limit_gb"] == ys.CACHE_GB_DEFAULT and d["limit_from"] == "default"
    by = {s["video_id"]: s for s in d["songs"]}
    assert set(by) == {A, B, C}
    a = by[A]
    assert a["bytes"] == 3000 + len(json.dumps({"height": 1080})) + 100 + 200 + 500
    assert a["title"] == "เพลงเอ" and a["plays"] == 3 and a["height"] == 1080
    assert a["has_video"] and a["has_ai"]
    assert not by[C]["has_video"]  # leftovers still show, so they can be removed
    assert d["used_bytes"] == sum(s["bytes"] for s in d["songs"])
    assert d["songs"][0]["video_id"] == A  # largest first


def test_needs_the_host():
    assert TestClient(app).get("/api/system/cache").status_code == 401
    assert TestClient(app).delete(f"/api/system/cache/{A}").status_code == 401


def test_delete_removes_all_of_a_songs_files(tmp_path):
    c = _host()
    r = c.delete(f"/api/system/cache/{A}")
    assert r.status_code == 200 and r.json()["freed_bytes"] > 3000
    assert not list(tmp_path.glob(f"{A}.*"))
    assert (tmp_path / f"{B}.mp4").exists()


def test_the_playing_song_cannot_be_deleted(tmp_path):
    state.current_song = {"video_id": A, "queue_id": "q1", "title": "เพลงเอ"}
    c = _host()
    assert c.delete(f"/api/system/cache/{A}").status_code == 409
    assert (tmp_path / f"{A}.mp4").exists()
    song = {s["video_id"]: s for s in c.get("/api/system/cache").json()["songs"]}[A]
    assert song["playing"] is True


def test_bad_id_is_refused():
    assert _host().delete("/api/system/cache/..%2Fetc").status_code in (400, 404)


def test_limit_is_saved_and_a_smaller_one_frees_space(tmp_path):
    c = _host()
    r = c.post("/api/system/cache/limit", json={"gb": 50})
    assert r.status_code == 200 and r.json()["limit_gb"] == 50
    assert json.loads((tmp_path / "settings.json").read_text())["cache_gb"] == 50
    assert c.get("/api/system/cache").json()["limit_from"] == "settings"
    assert c.post("/api/system/cache/limit", json={"gb": 0.2}).status_code == 422
    # Below what is used: least recently used songs go, protected ones stay.
    app_main._playlist_songs[B] = True
    try:
        ys._save_setting("cache_gb", 1)
        import os
        os.utime(tmp_path / f"{A}.mp4", (1, 1))  # A played longest ago
        monkey_limit = 3500  # bytes: A alone is over this
        ys_limit = ys._cache_limit_bytes
        ys._cache_limit_bytes = lambda: monkey_limit
        try:
            removed = ys.prune_cache()
        finally:
            ys._cache_limit_bytes = ys_limit
        assert removed == [A]
        assert (tmp_path / f"{B}.mp4").exists()
    finally:
        app_main._playlist_songs.pop(B, None)


def test_env_limit_is_used_until_one_is_set(monkeypatch):
    monkeypatch.setenv("KARAOKE_CACHE_GB", "35")
    assert ys.cache_limit_gb() == (35.0, "env")
    ys.set_cache_limit_gb(12)
    assert ys.cache_limit_gb() == (12.0, "settings")

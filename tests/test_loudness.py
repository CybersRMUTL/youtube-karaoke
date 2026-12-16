"""Every song at the same loudness; the AI music at the song's loudness."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from app import loudness_service as L
from app.auth import get_host_pin
from app.main import app

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def _tone(path, volume: float, seconds: int = 4) -> None:
    subprocess.run(
        ["ffmpeg", "-v", "quiet", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-af", f"volume={volume}", "-ac", "2", str(path)],
        check=True,
    )


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(L, "get_chunk_path", lambda vid, i: tmp_path / f"{vid}.ai" / f"chunk_{i:03d}.flac")
    monkeypatch.setattr(L, "load_manifest", lambda vid: _manifest(tmp_path, vid))
    return tmp_path


def _manifest(tmp_path, vid):
    p = tmp_path / f"{vid}.ai" / "manifest.json"
    return json.loads(p.read_text()) if p.exists() else None


def test_quiet_and_loud_songs_are_brought_to_one_level(cache):
    _tone(cache / "quietsong01.mp4", 2.0)  # ffmpeg's tone is 1/8 full scale: about -18 LUFS
    _tone(cache / "loudsong001.mp4", 7.0)  # about -7 LUFS
    quiet, loud = L.loudness("quietsong01"), L.loudness("loudsong001")
    assert quiet["song_gain_db"] > 0 > loud["song_gain_db"]
    # Within the limits, both end at the target.
    for r in (quiet, loud):
        if abs(r["song_gain_db"]) < L.MAX_BOOST_DB:
            assert r["lufs"] + r["song_gain_db"] == pytest.approx(L.TARGET_LUFS, abs=0.2)
    assert quiet["song_gain_db"] <= L.MAX_BOOST_DB


def test_ai_music_is_raised_to_the_song_and_measured_once(cache, monkeypatch):
    _tone(cache / "songwithai1.mp4", 4.0, seconds=6)
    ai = cache / "songwithai1.ai"
    ai.mkdir()
    for i in range(2):
        _tone(ai / f"chunk_{i:03d}.flac", 2.0, seconds=3)  # about 6 dB quieter
    (ai / "manifest.json").write_text(json.dumps({"chunks": [{"index": 0, "done": True}, {"index": 1, "done": True}]}))
    r = L.loudness("songwithai1")
    assert r["inst_gain_db"] == pytest.approx(6.0, abs=0.5)

    calls = []
    monkeypatch.setattr(L, "measure_lufs", lambda inputs: calls.append(inputs))
    assert L.loudness("songwithai1") == r  # kept: nothing measured again
    assert calls == []


def test_a_song_not_here_is_left_as_it_is(cache):
    r = L.loudness("notherexxxx")
    assert r["song_gain_db"] == 0.0 and r["inst_gain_db"] == 0.0


def test_the_room_can_turn_it_off_and_it_is_remembered():
    with TestClient(app) as c:
        assert c.get("/api/state").json()["audio_fx"]["loudness_match"] is True
        assert c.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 200
        r = c.post("/api/audio-fx", json={"loudness_match": False})
        assert r.json()["audio_fx"]["loudness_match"] is False
        assert c.get("/api/loudness/bad id").status_code in (400, 404)
    from app.youtube_service import read_settings

    assert read_settings()["loudness_match"] is False

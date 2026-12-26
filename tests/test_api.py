import asyncio
import json
"""Integration tests for FastAPI routes, Host auth, queue, audio FX, and WebSocket sync."""

import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.auth import get_host_pin
from app.main import app, playlist_service, state


@pytest.fixture(autouse=True)
def _bad_subtitle_marks_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr("app.youtube_service._BAD_SUBS_PATH", tmp_path / "bad_subtitles.json")
    monkeypatch.setattr("app.youtube_service._bad_subs", None)


@pytest.fixture(autouse=True)
def _library_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(app_main.library, "path", tmp_path / "library.json")
    monkeypatch.setattr(app_main.library, "_songs", None)


@pytest.fixture(autouse=True)
def _disable_background_media_jobs(monkeypatch):
    monkeypatch.setattr(app_main, "prefetch_media", lambda _vid: None)
    monkeypatch.setattr(app_main, "trigger_ai_separation", lambda *_a, **_k: None)
    monkeypatch.setattr(app_main, "_request_lyric_alignment", lambda *_a, **_k: None)
    monkeypatch.setattr("app.youtube_service._alignment_requester", None)


def _reset_state():
    state.current_song = None
    state.queue.clear()
    state.playback.update(
        {
            "is_playing": False,
            "position": 0.0,
            "duration": 0.0,
            "volume": 1.0,
            "seek_to": None,
            "seek_nonce": 0,
        }
    )
    state.audio_fx.update(
        {
            "vocal_cut": False,
            "vocal_cut_strength": 1.0,
            "guide_vocal": False,
            "guide_vocal_level": 0.5,
            "pitch_semitones": 0,
            "eq_preset": "bass",
            "eq_bands": [7.0, 4.0, 0.0, 1.0, 2.0],
            "audio_enhance": True,
        }
    )
    state.lyrics.update({"mode": "auto", "lang": None, "offset_ms": 0})
    state.eq_profiles = []
    state.guest_requests_enabled = True
    state.auto_score_enabled = True
    state.listen_mode = False
    state._saved_karaoke_fx = None
    state._last_auto_scored_queue_id = None


def _login_host(client: TestClient) -> None:
    res = client.post("/api/auth/login", json={"pin": get_host_pin()})
    assert res.status_code == 200
    assert res.json()["authenticated"] is True


def test_pages_and_network_info():
    _reset_state()
    client = TestClient(app)
    assert client.get("/").status_code == 200
    assert client.get("/stage").status_code == 200
    assert client.get("/join").status_code == 200

    # Unauthenticated /control serves login page
    unauth_ctrl = client.get("/control")
    assert unauth_ctrl.status_code == 200
    assert "HOST ONLY" in unauth_ctrl.text

    qr = client.get("/api/qr.svg?target=join")
    assert qr.status_code == 200
    assert "image/svg+xml" in qr.headers["content-type"]
    net = client.get("/api/network-info")
    assert net.status_code == 200
    assert "control_url" in net.json()
    assert "join_url" in net.json()


def test_host_auth_protection():
    _reset_state()
    client = TestClient(app)

    # Host-only endpoints must reject unauthenticated callers
    assert client.post("/api/playback", json={"is_playing": True}).status_code == 401
    assert client.post("/api/audio-fx", json={"vocal_cut": True}).status_code == 401
    assert client.post("/api/queue/next").status_code == 401
    assert client.post("/api/guest-settings", json={"enabled": False}).status_code == 401
    assert (
        client.post(
            "/api/queue/add",
            json={"video_id": "dQw4w9WgXcQ", "title": "Test", "is_guest": False},
        ).status_code
        == 401
    )

    # Wrong PIN fails
    bad = client.post("/api/auth/login", json={"pin": "000000-wrong"})
    assert bad.status_code == 401

    # Valid PIN grants access to full /control UI
    _login_host(client)
    auth_ctrl = client.get("/control")
    assert auth_ctrl.status_code == 200
    assert "Karaoke Controller" in auth_ctrl.text
    assert "HOST ONLY" not in auth_ctrl.text


def test_queue_and_audio_fx_flow():
    _reset_state()
    client = TestClient(app)
    _login_host(client)

    song1 = {
        "video_id": "dQw4w9WgXcQ",
        "title": "Song 1 (Karaoke)",
        "channel": "KaraokeCh",
        "duration": 210,
        "duration_text": "3:30",
        "is_karaoke": True,
        "requested_by": "ต้น",
        "play_now": False,
    }
    song2 = {
        "video_id": "9bZkp7q19f0",
        "title": "Song 2 (MV)",
        "channel": "Official",
        "duration": 250,
        "duration_text": "4:10",
        "is_karaoke": False,
        "play_now": False,
    }

    # Adding with play_now=False should queue without auto-starting
    r1 = client.post("/api/queue/add", json=song1)
    assert r1.status_code == 200
    assert r1.json()["current_song"] is None
    assert r1.json()["playback"]["is_playing"] is False
    assert len(r1.json()["queue"]) == 1

    # Second song also goes to queue
    r2 = client.post("/api/queue/add", json=song2)
    assert len(r2.json()["queue"]) == 2

    # Pressing Play starts the first queued song
    play_res = client.post("/api/playback", json={"is_playing": True})
    assert play_res.status_code == 200
    assert play_res.json()["current_song"]["video_id"] == "dQw4w9WgXcQ"
    assert play_res.json()["current_song"]["requested_by"] == "ต้น"
    assert play_res.json()["playback"]["is_playing"] is True
    assert len(play_res.json()["queue"]) == 1

    # Audio FX: Vocal cut + Key shift + EQ
    fx = client.post(
        "/api/audio-fx",
        json={
            "vocal_cut": True,
            "vocal_cut_strength": 0.85,
            "pitch_semitones": 2,
            "eq_preset": "karaoke",
            "eq_bands": [4, 2, -5, 2, 4],
            "audio_enhance": True,
        },
    )
    assert fx.status_code == 200
    assert fx.json()["audio_fx"]["vocal_cut"] is True
    assert fx.json()["audio_fx"]["pitch_semitones"] == 2
    assert fx.json()["audio_fx"]["eq_preset"] == "karaoke"
    assert fx.json()["audio_fx"]["eq_bands"] == [4.0, 2.0, -5.0, 2.0, 4.0]
    assert fx.json()["audio_fx"]["audio_enhance"] is True

    # Next song
    nxt = client.post("/api/queue/next")
    assert nxt.status_code == 200
    assert nxt.json()["current_song"]["video_id"] == "9bZkp7q19f0"
    assert len(nxt.json()["queue"]) == 0


def test_websocket_sync():
    _reset_state()
    client = TestClient(app)
    with client.websocket_connect("/ws") as ws:
        init_msg = ws.receive_json()
        assert init_msg["type"] == "state"

        ws.send_json({"type": "progress", "position": 12.5, "duration": 200.0})
        prog = ws.receive_json()
        assert prog["type"] == "progress"
        assert prog["position"] == 12.5


def test_multi_stage_master_follower_sync(monkeypatch):
    _reset_state()
    monkeypatch.setenv("KARAOKE_SKIP_AI_WARMUP", "1")
    # One event loop for both sockets (the context manager shares it): the server sends
    # from one connection's handler to the other, which across two test loops can be
    # lost and leave the test waiting forever.
    with TestClient(app) as client, client.websocket_connect("/ws") as ws1:
        assert ws1.receive_json()["type"] == "state"
        ws1.send_json({"type": "register_stage"})
        role1 = ws1.receive_json()
        assert role1 == {"type": "stage_role", "is_master": True}

        with client.websocket_connect("/ws") as ws2:
            assert ws2.receive_json()["type"] == "state"
            ws2.send_json({"type": "register_stage"})
            role2 = ws2.receive_json()
            assert role2 == {"type": "stage_role", "is_master": False}

            # Follower progress is ignored; Master progress is broadcast to both
            ws2.send_json({"type": "progress", "position": 99.0, "duration": 200.0})
            ws1.send_json({"type": "progress", "position": 45.0, "duration": 200.0})
            msg_on_2 = ws2.receive_json()
            while msg_on_2["type"] == "state":  # Control learns how many Stage screens there are
                msg_on_2 = ws2.receive_json()
            assert msg_on_2["type"] == "progress"
            assert msg_on_2["position"] == 45.0


def test_guest_requests_toggle():
    _reset_state()
    host_client = TestClient(app)
    _login_host(host_client)

    guest_client = TestClient(app)

    # Disable guest requests
    res = host_client.post("/api/guest-settings", json={"enabled": False})
    assert res.status_code == 200
    assert res.json()["guest_requests_enabled"] is False

    # Guest request should be rejected with 403
    guest_song = {
        "video_id": "dQw4w9WgXcQ",
        "title": "Guest Song",
        "requested_by": "เมย์",
        "is_guest": True,
    }
    blocked = guest_client.post("/api/queue/add", json=guest_song)
    assert blocked.status_code == 403

    # Re-enable guest requests
    res2 = host_client.post("/api/guest-settings", json={"enabled": True})
    assert res2.status_code == 200
    assert res2.json()["guest_requests_enabled"] is True

    allowed = guest_client.post("/api/queue/add", json=guest_song)
    assert allowed.status_code == 200
    assert len(allowed.json()["queue"]) == 1
    assert allowed.json()["queue"][0]["requested_by"] == "เมย์"


def test_queue_drag_reorder_host_and_guest():
    _reset_state()
    host_client = TestClient(app)
    _login_host(host_client)
    guest_client = TestClient(app)

    # Add 2 songs from Guest "เมย์" and "ต้น"
    r1 = guest_client.post(
        "/api/queue/add",
        json={"video_id": "dQw4w9WgXcQ", "title": "S1", "requested_by": "เมย์", "is_guest": True},
    )
    r2 = guest_client.post(
        "/api/queue/add",
        json={"video_id": "9bZkp7q19f0", "title": "S2", "requested_by": "ต้น", "is_guest": True},
    )
    q1_id = r1.json()["queue"][0]["queue_id"]
    q2_id = r2.json()["queue"][1]["queue_id"]

    # Guest "เมย์" can reorder her own song to index 1
    g_move = guest_client.post(
        f"/api/queue/{q1_id}/reorder",
        json={"new_index": 1, "is_guest": True, "requested_by": "เมย์"},
    )
    assert g_move.status_code == 200
    assert [q["queue_id"] for q in g_move.json()["queue"]] == [q2_id, q1_id]

    # Guest "เมย์" cannot reorder "ต้น"'s song
    g_forbid = guest_client.post(
        f"/api/queue/{q2_id}/reorder",
        json={"new_index": 1, "is_guest": True, "requested_by": "เมย์"},
    )
    assert g_forbid.status_code == 403

    # Host can reorder any song
    h_move = host_client.post(f"/api/queue/{q1_id}/reorder", json={"new_index": 0})
    assert h_move.status_code == 200
    assert [q["queue_id"] for q in h_move.json()["queue"]] == [q1_id, q2_id]


def test_party_soundboard_sfx():
    _reset_state()
    host_client = TestClient(app)
    guest_client = TestClient(app)

    # Guest cannot trigger sfx
    assert guest_client.post("/api/sfx", json={"effect": "applause"}).status_code == 401

    _login_host(host_client)
    res_app = host_client.post("/api/sfx", json={"effect": "applause"})
    assert res_app.status_code == 200
    assert res_app.json()["effect"] == "applause"

    res_score = host_client.post("/api/sfx", json={"effect": "score"})
    assert res_score.status_code == 200
    assert 80 <= res_score.json()["score"] <= 100

    res_horn = host_client.post("/api/sfx", json={"effect": "horn"})
    assert res_horn.status_code == 200
    assert res_horn.json()["effect"] == "horn"

    for crowd in ("whistle", "roar", "scream", "ovation"):
        res_crowd = host_client.post("/api/sfx", json={"effect": crowd})
        assert res_crowd.status_code == 200
        assert res_crowd.json()["effect"] == crowd

    assert host_client.post("/api/sfx", json={"effect": "fireworks"}).status_code == 422

    res_vol = host_client.post("/api/audio-fx", json={"sfx_volume": 1.35})
    assert res_vol.status_code == 200
    assert res_vol.json()["audio_fx"]["sfx_volume"] == 1.35


def test_every_soundboard_button_is_a_known_effect():
    import re
    from pathlib import Path

    _reset_state()
    host_client = TestClient(app)
    _login_host(host_client)
    html = (Path(__file__).resolve().parents[1] / "static" / "control.html").read_text(encoding="utf-8")
    effects = set(re.findall(r'data-sfx="([a-z_]+)"', html))
    assert {"applause", "whistle", "roar", "scream", "ovation"} <= effects
    for effect in sorted(effects):
        assert host_client.post("/api/sfx", json={"effect": effect}).status_code == 200, effect


def test_auto_score_before_song_end():
    _reset_state()
    host_client = TestClient(app)
    guest_client = TestClient(app)

    # Default is enabled
    assert host_client.get("/api/state").json()["auto_score_enabled"] is True
    assert guest_client.post("/api/auto-score-settings", json={"enabled": False}).status_code == 401

    _login_host(host_client)
    res = host_client.post(
        "/api/queue/add",
        json={
            "video_id": "dQw4w9WgXcQ",
            "title": "Test Song",
            "requested_by": "เมย์",
            "play_now": True,
        },
    )
    qid = res.json()["current_song"]["queue_id"]

    with host_client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "state"
        ws.send_json({"type": "auto_score", "queue_id": qid})
        sfx = ws.receive_json()
        assert sfx["type"] == "sfx"
        assert sfx["effect"] == "score"
        assert sfx["requester"] == "เมย์"
        assert 80 <= sfx["score"] <= 100

    # Toggle OFF
    off_res = host_client.post("/api/auto-score-settings", json={"enabled": False})
    assert off_res.status_code == 200
    assert off_res.json()["auto_score_enabled"] is False


def test_ai_vocal_status_and_instrumental_endpoint():
    _reset_state()
    client = TestClient(app)
    st = client.get("/api/ai-status/dQw4w9WgXcQ")
    assert st.status_code == 200
    assert st.json()["available"] is True

    # Invalid ID rejected
    assert client.get("/api/ai-status/bad!id").status_code == 400
    assert st.json()["chunks"] == []
    # Missing instrumental chunk returns 404
    assert client.get("/api/instrumental/nonexistent1/chunk/0").status_code == 404


def test_ai_chunk_plan_and_chunk_endpoint(tmp_path, monkeypatch):
    from app import ai_vocal_service as ai

    plan = ai.plan_chunks(263.663)
    assert plan[0] == (0.0, 10.0) and plan[1] == (10.0, 30.0) and plan[2] == (30.0, 60.0)
    assert plan[-1][1] == 263.663
    assert all(a[1] == b[0] for a, b in zip(plan, plan[1:]))
    # A tiny tail is merged into the previous chunk instead of becoming its own chunk.
    assert ai.plan_chunks(62.0)[-1] == (30.0, 62.0)

    monkeypatch.setattr(ai, "CACHE_DIR", tmp_path)
    vid = "abcdefghijk"
    ai.get_ai_dir(vid).mkdir()
    ai._save_manifest(
        vid,
        {
            "model": ai.MODEL_FILENAME,
            "version": ai.MANIFEST_VERSION,
            "duration": 30.0,
            "complete": False,
            "chunks": [
                {"index": 0, "start": 0.0, "end": 10.0, "done": True},
                {"index": 1, "start": 10.0, "end": 30.0, "done": False},
            ],
        },
    )
    ai.get_chunk_path(vid, 0).write_bytes(b"fLaC")
    ai.get_chunk_path(vid, 0, "vocals").write_bytes(b"fLaC-vocal")
    client = TestClient(app)
    st = client.get(f"/api/ai-status/{vid}").json()
    assert st["ready"] is False
    assert st["chunks"] == [{"index": 0, "start": 0.0, "end": 10.0}]
    res = client.get(f"/api/instrumental/{vid}/chunk/0")
    assert res.status_code == 200 and res.headers["content-type"] == "audio/flac"
    voc = client.get(f"/api/instrumental/{vid}/chunk/0?stem=vocals")
    assert voc.status_code == 200 and voc.content == b"fLaC-vocal"
    assert client.get(f"/api/instrumental/{vid}/chunk/0?stem=bogus").status_code == 422
    assert client.get(f"/api/instrumental/{vid}/chunk/1").status_code == 404


def test_toggle_song_karaoke_override():
    _reset_state()
    host_client = TestClient(app)
    guest_client = TestClient(app)

    _login_host(host_client)
    # Add song mistakenly marked as karaoke
    add_res = host_client.post(
        "/api/queue/add",
        json={
            "video_id": "dQw4w9WgXcQ",
            "title": "Fake Karaoke Song",
            "is_karaoke": True,
            "play_now": False,
        },
    )
    assert add_res.status_code == 200
    qid = add_res.json()["queue"][0]["queue_id"]
    assert add_res.json()["queue"][0]["is_karaoke"] is True

    # Guest cannot toggle mode
    assert guest_client.post(f"/api/queue/{qid}/karaoke").status_code == 401
    assert guest_client.post("/api/song/current/karaoke").status_code == 401

    # Host overrides queued song to MV + SUB (is_karaoke=False)
    q_toggle = host_client.post(f"/api/queue/{qid}/karaoke")
    assert q_toggle.status_code == 200
    assert q_toggle.json()["queue"][0]["is_karaoke"] is False

    # Play it and toggle current song back to KARAOKE (is_karaoke=True)
    play_res = host_client.post(f"/api/queue/{qid}/play")
    assert play_res.status_code == 200
    assert play_res.json()["current_song"]["is_karaoke"] is False

    cur_toggle = host_client.post("/api/song/current/karaoke")
    assert cur_toggle.status_code == 200
    assert cur_toggle.json()["current_song"]["is_karaoke"] is True

    # Explicit override to False
    cur_force = host_client.post("/api/song/current/karaoke", json={"is_karaoke": False})
    assert cur_force.status_code == 200
    assert cur_force.json()["current_song"]["is_karaoke"] is False


def test_playlist_crud_and_playback(tmp_path):
    _reset_state()
    old_path = playlist_service._storage_path
    playlist_service._storage_path = tmp_path / "playlists.json"
    try:
        guest_client = TestClient(app)
        host_client = TestClient(app)
        _login_host(host_client)

        # Unauthenticated requests rejected
        assert guest_client.get("/api/playlists").status_code == 401
        assert guest_client.post("/api/playlists", json={"name": "Nope"}).status_code == 401

        # Create playlist
        c_res = host_client.post("/api/playlists", json={"name": "เพลงชิลล์"})
        assert c_res.status_code == 200
        pl = c_res.json()["playlist"]
        pl_id = pl["playlist_id"]
        assert pl["name"] == "เพลงชิลล์"
        assert pl["songs"] == []

        # Rename playlist
        r_res = host_client.patch(f"/api/playlists/{pl_id}", json={"name": "ฟังสบายๆ"})
        assert r_res.status_code == 200
        assert r_res.json()["playlists"][0]["name"] == "ฟังสบายๆ"

        # Add songs (second add of same video_id should deduplicate)
        s1 = {
            "video_id": "dQw4w9WgXcQ",
            "title": "Song One",
            "channel": "Artist A",
            "duration": 200,
            "duration_text": "3:20",
            "is_karaoke": False,
        }
        s2 = {
            "video_id": "9bZkp7q19f0",
            "title": "Song Two",
            "channel": "Artist B",
            "duration": 240,
            "duration_text": "4:00",
            "is_karaoke": False,
        }
        a1 = host_client.post(f"/api/playlists/{pl_id}/songs", json=s1)
        assert a1.status_code == 200
        assert a1.json()["added"] is True
        a1_dup = host_client.post(f"/api/playlists/{pl_id}/songs", json=s1)
        assert a1_dup.status_code == 200
        assert a1_dup.json()["added"] is False

        a2 = host_client.post(f"/api/playlists/{pl_id}/songs", json=s2)
        assert a2.status_code == 200
        songs = a2.json()["playlist"]["songs"]
        assert len(songs) == 2

        # Play playlist (replace mode + listen_mode=True)
        play_res = host_client.post(
            f"/api/playlists/{pl_id}/play",
            json={"mode": "replace", "shuffle": False, "listen_mode": True},
        )
        assert play_res.status_code == 200
        snap = play_res.json()
        assert snap["current_song"]["video_id"] == "dQw4w9WgXcQ"
        assert len(snap["queue"]) == 1
        assert snap["queue"][0]["video_id"] == "9bZkp7q19f0"
        assert snap["listen_mode"] is True
        assert snap["audio_fx"]["vocal_cut"] is False

        # Save current queue + current song as a new playlist
        save_res = host_client.post(
            "/api/playlists",
            json={"name": "Saved Queue", "from_queue": True},
        )
        assert save_res.status_code == 200
        saved_pl = save_res.json()["playlist"]
        assert len(saved_pl["songs"]) == 2

        # Remove a song from playlist
        item_id = songs[0]["item_id"]
        rm_res = host_client.delete(f"/api/playlists/{pl_id}/songs/{item_id}")
        assert rm_res.status_code == 200
        assert len(rm_res.json()["playlist"]["songs"]) == 1

        # Delete playlist
        del_res = host_client.delete(f"/api/playlists/{pl_id}")
        assert del_res.status_code == 200
        list_res = host_client.get("/api/playlists")
        assert all(p["playlist_id"] != pl_id for p in list_res.json()["playlists"])
    finally:
        playlist_service._storage_path = old_path


def test_listen_mode_toggle_disables_vocal_cut():
    _reset_state()
    client = TestClient(app)
    assert client.post("/api/listen-mode", json={"enabled": True}).status_code == 401

    _login_host(client)
    # Set karaoke FX (vocal cut, pitch shift, karaoke EQ, enhance off)
    fx_res = client.post(
        "/api/audio-fx",
        json={
            "vocal_cut": True,
            "pitch_semitones": -3,
            "eq_preset": "karaoke",
            "eq_bands": [4.0, 2.0, -5.0, 2.0, 4.0],
            "audio_enhance": False,
        },
    )
    assert fx_res.status_code == 200
    assert fx_res.json()["audio_fx"]["vocal_cut"] is True

    # Enabling listen_mode forces vocal_cut OFF, pitch=0, audio_enhance=True; EQ is left alone
    lm_res = client.post("/api/listen-mode", json={"enabled": True})
    assert lm_res.status_code == 200
    snap = lm_res.json()
    assert snap["listen_mode"] is True
    assert snap["audio_fx"]["vocal_cut"] is False
    assert snap["audio_fx"]["pitch_semitones"] == 0
    assert snap["audio_fx"]["audio_enhance"] is True
    assert snap["audio_fx"]["eq_preset"] == "karaoke"
    assert snap["audio_fx"]["eq_bands"] == [4.0, 2.0, -5.0, 2.0, 4.0]

    # An EQ change made during listen mode is the room's EQ and survives leaving it
    client.post("/api/audio-fx", json={"eq_preset": "edm", "eq_bands": [6.0, 3.0, 0.0, 2.0, 3.0]})

    # Exiting listen_mode restores saved pitch/enhance; EQ stays as set
    lm_off = client.post("/api/listen-mode", json={"enabled": False})
    assert lm_off.status_code == 200
    assert lm_off.json()["listen_mode"] is False
    assert lm_off.json()["audio_fx"]["pitch_semitones"] == -3
    assert lm_off.json()["audio_fx"]["audio_enhance"] is False
    assert lm_off.json()["audio_fx"]["eq_preset"] == "edm"
    assert lm_off.json()["audio_fx"]["eq_bands"] == [6.0, 3.0, 0.0, 2.0, 3.0]

    # Turning vocal_cut back ON automatically exits listen_mode
    client.post("/api/listen-mode", json={"enabled": True})
    fx2_res = client.post("/api/audio-fx", json={"vocal_cut": True})
    assert fx2_res.status_code == 200
    assert fx2_res.json()["audio_fx"]["vocal_cut"] is True
    assert fx2_res.json()["listen_mode"] is False


def test_pitch_shift_range_plus_minus_10():
    _reset_state()
    client = TestClient(app)
    _login_host(client)

    assert client.post("/api/audio-fx", json={"pitch_semitones": 10}).json()["audio_fx"]["pitch_semitones"] == 10
    assert client.post("/api/audio-fx", json={"pitch_semitones": -10}).json()["audio_fx"]["pitch_semitones"] == -10
    assert client.post("/api/audio-fx", json={"pitch_semitones": 11}).status_code == 422
    assert client.post("/api/audio-fx", json={"pitch_semitones": -11}).status_code == 422


def test_guest_delete_own_queue_song():
    _reset_state()
    guest_client = TestClient(app)

    # Guest adds two songs under different names
    r1 = guest_client.post(
        "/api/queue/add",
        json={"video_id": "dQw4w9WgXcQ", "title": "Alice Song", "requested_by": "Alice", "is_guest": True},
    )
    r2 = guest_client.post(
        "/api/queue/add",
        json={"video_id": "9bZkp7q19f0", "title": "Bob Song", "requested_by": "Bob", "is_guest": True},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    queue = r2.json()["queue"]
    alice_qid = queue[0]["queue_id"]
    bob_qid = queue[1]["queue_id"]

    # Without is_guest=true -> 401
    assert guest_client.delete(f"/api/queue/{alice_qid}").status_code == 401

    # Alice cannot delete Bob's song -> 403
    assert (
        guest_client.delete(
            f"/api/queue/{bob_qid}?is_guest=true&requested_by=Alice"
        ).status_code
        == 403
    )

    # Alice can delete her own song -> 200
    del_res = guest_client.delete(
        f"/api/queue/{alice_qid}?is_guest=true&requested_by=Alice"
    )
    assert del_res.status_code == 200
    remaining = del_res.json()["queue"]
    assert len(remaining) == 1
    assert remaining[0]["queue_id"] == bob_qid


def test_ai_next_chunk_follows_playhead():
    from app.ai_vocal_service import _next_pending_chunk

    chunks = [
        {"index": 0, "start": 0.0, "end": 10.0, "done": True},
        {"index": 1, "start": 10.0, "end": 30.0, "done": False},
        {"index": 2, "start": 30.0, "end": 60.0, "done": False},
        {"index": 3, "start": 60.0, "end": 90.0, "done": False},
    ]
    assert _next_pending_chunk(chunks, None)["index"] == 1
    assert _next_pending_chunk(chunks, 65.0)["index"] == 3  # after a seek
    # Deep inside chunk 2 (ends at 60s): too late to help, go to the next chunk instead.
    assert _next_pending_chunk(chunks, 57.0)["index"] == 3
    assert _next_pending_chunk(chunks, 95.0)["index"] == 1  # past the end: fill the gaps
    chunks[3]["done"] = True
    assert _next_pending_chunk(chunks, 65.0)["index"] == 1


def test_static_files_always_revalidate_and_ws_sends_build():
    client = TestClient(app)
    res = client.get("/static/stage.js")
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-cache"
    assert "?v=" not in client.get("/stage").text
    with client.websocket_connect("/ws") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "state" and snap["build"] == app_main.BUILD_ID


def test_guide_vocal_mode_rides_on_vocal_cut():
    _reset_state()
    client = TestClient(app)
    assert client.post("/api/audio-fx", json={"guide_vocal": True}).status_code == 401
    _login_host(client)

    fx = client.post("/api/audio-fx", json={"guide_vocal": True, "guide_vocal_level": 0.3}).json()["audio_fx"]
    assert fx["guide_vocal"] is True and fx["vocal_cut"] is True and fx["guide_vocal_level"] == 0.3

    fx = client.post("/api/audio-fx", json={"guide_vocal_level": 1.5}).json()["audio_fx"]
    assert fx["guide_vocal_level"] == 1.5
    assert client.post("/api/audio-fx", json={"guide_vocal_level": 1.6}).status_code == 422

    # Switching to a full cut keeps vocal_cut on and drops the guide
    fx = client.post("/api/audio-fx", json={"vocal_cut": True, "guide_vocal": False}).json()["audio_fx"]
    assert fx["vocal_cut"] is True and fx["guide_vocal"] is False

    # Turning vocal cut off also turns the guide off
    client.post("/api/audio-fx", json={"guide_vocal": True})
    fx = client.post("/api/audio-fx", json={"vocal_cut": False}).json()["audio_fx"]
    assert fx["vocal_cut"] is False and fx["guide_vocal"] is False

    # Listen mode turns both off
    client.post("/api/audio-fx", json={"guide_vocal": True})
    snap = client.post("/api/listen-mode", json={"enabled": True}).json()
    assert snap["audio_fx"]["guide_vocal"] is False and snap["audio_fx"]["vocal_cut"] is False
    client.post("/api/listen-mode", json={"enabled": False})


def test_queue_reports_which_songs_have_subtitles():
    _reset_state()
    assert app_main._subtitle_kind({"has_subtitles": False}) == "none"
    assert app_main._subtitle_kind({"has_subtitles": True, "source": "lrclib"}) == "lrc"
    assert (
        app_main._subtitle_kind({"has_subtitles": True, "source": "lrclib", "pronunciation_aligned": {}})
        == "synced"
    )
    assert app_main._subtitle_kind({"has_subtitles": True, "source": "youtube_auto"}) == "auto"
    state.queue.append(state._make_queue_item({"video_id": "abcdefghijk", "title": "x"}))
    state.subtitle_status.update({"abcdefghijk": "none", "zzzzzzzzzzz": "lrc"})
    # Only songs in the room are sent; a song that left the queue isn't.
    assert state.snapshot()["subtitle_status"] == {"abcdefghijk": "none"}
    app_main._subtitles_changed("abcdefghijk")
    assert "abcdefghijk" not in state.subtitle_status
    state.subtitle_status.clear()
    _reset_state()


def test_lyrics_check_for_search_results(monkeypatch):
    _reset_state()
    app_main._lyrics_found.clear()
    calls = []

    async def fake_search(title, target_duration=None, target_artist=""):
        calls.append(title)
        return [{"id": 1}] if "found" in title else []

    monkeypatch.setattr(app_main, "search_lrclib", fake_search)
    state.subtitle_status["ccccccccccc"] = "synced"  # already checked in full
    client = TestClient(app)
    body = {
        "songs": [
            {"video_id": "aaaaaaaaaaa", "title": "found song", "channel": "x", "duration": 200},
            {"video_id": "bbbbbbbbbbb", "title": "missing song", "channel": "x", "duration": 200},
            {"video_id": "ccccccccccc", "title": "found too", "channel": "x", "duration": 200},
            {"video_id": "bad id!", "title": "found", "channel": "x", "duration": 1},
        ]
    }
    resp = client.post("/api/lyrics/check", json=body)
    assert resp.status_code == 200
    assert resp.json()["status"] == {"aaaaaaaaaaa": "lrc", "bbbbbbbbbbb": "none", "ccccccccccc": "synced"}
    client.post("/api/lyrics/check", json=body)
    assert sorted(calls) == ["found song", "missing song"]  # cached the second time
    state.subtitle_status.clear()


def test_foreign_lyrics_setting_is_host_only_and_in_state():
    _reset_state()
    guest = TestClient(app)
    assert guest.post("/api/foreign-lyrics", json={"mode": "original"}).status_code in (401, 403)
    host = TestClient(app)
    _login_host(host)
    snap = host.post("/api/foreign-lyrics", json={"mode": "original"}).json()
    assert snap["foreign_lyrics"] == "original"
    assert host.post("/api/foreign-lyrics", json={"mode": "klingon"}).status_code == 422
    assert host.post("/api/foreign-lyrics", json={"mode": "en"}).json()["foreign_lyrics"] == "en"


def test_listen_mode_still_separates_songs_to_time_their_lyrics(monkeypatch):
    _reset_state()
    queued = []
    monkeypatch.setattr(app_main, "_queue_ai", lambda v: queued.append(v))
    monkeypatch.setattr(app_main, "is_media_cached", lambda v: True)
    state.listen_mode = True
    state.queue.extend([
        {"video_id": "listen00001", "queue_id": "q1", "title": "a", "is_karaoke": False},
        {"video_id": "karaoke0001", "queue_id": "q2", "title": "b", "is_karaoke": True},
    ])
    app_main._prepare_upcoming()
    assert queued == ["listen00001"]
    state.listen_mode = False
    _reset_state()


def test_picture_quality_setting_is_host_only_and_in_state(monkeypatch, tmp_path):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(ys, "_video_height", 1080)
    _reset_state()
    guest = TestClient(app)
    assert guest.post("/api/video-quality", json={"height": 2160}).status_code in (401, 403)
    host = TestClient(app)
    _login_host(host)
    assert host.get("/api/state").json()["video_height"] == 1080
    assert host.post("/api/video-quality", json={"height": 2160}).json()["video_height"] == 2160
    assert host.post("/api/video-quality", json={"height": 999}).status_code == 400
    assert host.post("/api/video-quality", json={"height": 1440}).json()["video_height"] == 1440


def test_only_waiting_songs_get_a_sharper_picture_never_the_one_playing(monkeypatch):
    _reset_state()
    started = []
    monkeypatch.setattr(app_main, "wants_sharper_picture", lambda v: True)
    monkeypatch.setattr(app_main, "upgrade_picture", lambda v, can_replace: started.append((v, can_replace)))
    state.current_song = {"video_id": "playing0001", "queue_id": "q0", "title": "a"}
    state.queue.extend([
        {"video_id": "playing0001", "queue_id": "q1", "title": "again"},
        {"video_id": "waiting0001", "queue_id": "q2", "title": "b"},
    ])
    app_main._sharpen_upcoming()
    assert [v for v, _ in started] == ["waiting0001"]
    can_replace = started[0][1]
    assert can_replace("waiting0001")
    state.current_song = {"video_id": "waiting0001", "queue_id": "q2", "title": "b"}
    assert not can_replace("waiting0001")  # started playing while its picture downloaded
    _reset_state()


def test_queue_shows_search_check_until_full_check(monkeypatch):
    _reset_state()
    app_main._lyrics_found.clear()
    state.subtitle_hint.clear()

    async def fake_search(title, target_duration=None, target_artist=""):
        return [{"id": 1}]

    monkeypatch.setattr(app_main, "search_lrclib", fake_search)
    client = TestClient(app)
    client.post("/api/lyrics/check", json={"songs": [{"video_id": "hhhhhhhhhhh", "title": "x"}]})
    state.queue.append(state._make_queue_item({"video_id": "hhhhhhhhhhh", "title": "x"}))
    assert state.snapshot()["subtitle_status"] == {"hhhhhhhhhhh": "lrc"}
    state.subtitle_status["hhhhhhhhhhh"] = "none"  # the full check overrides the quick one
    assert state.snapshot()["subtitle_status"] == {"hhhhhhhhhhh": "none"}
    state.subtitle_status.clear()
    state.subtitle_hint.clear()
    _reset_state()


def test_duet_colors_setting():
    _reset_state()
    host = TestClient(app)
    _login_host(host)
    assert host.get("/api/state").json()["lyrics"]["duet_colors"] is True
    snap = host.post("/api/lyrics", json={"duet_colors": False}).json()
    assert snap["lyrics"]["duet_colors"] is False
    snap = host.post("/api/lyrics", json={"mode": "always"}).json()
    assert snap["lyrics"]["duet_colors"] is False  # other lyric settings leave it alone
    host.post("/api/lyrics", json={"duet_colors": True, "mode": "auto"})


def test_playlist_songs_get_prepared_one_step_at_a_time_when_the_room_is_idle(monkeypatch):
    calls: list[tuple[str, str]] = []
    cached = {"cached00001"}
    separated: set[str] = set()
    monkeypatch.setattr(app_main, "prefetch_media", lambda v: calls.append(("download", v)))
    monkeypatch.setattr(app_main, "_queue_ai", lambda v, background=False: calls.append(("separate", v)))
    monkeypatch.setattr(app_main, "_request_lyric_alignment", lambda v: calls.append(("listen", v)))
    monkeypatch.setattr(app_main, "is_media_cached", lambda v: v in cached)
    monkeypatch.setattr(app_main, "is_ai_available", lambda: True)
    monkeypatch.setattr(app_main, "get_ai_status", lambda v: {"ready": v in separated})
    monkeypatch.setattr(app_main, "ai_is_busy", lambda: False)
    monkeypatch.setattr(app_main, "is_downloading", lambda: False)
    monkeypatch.setattr(app_main, "downloads_backing_off", lambda: False)
    monkeypatch.setattr(app_main, "get_playlist_prefetch", lambda: True)
    monkeypatch.setattr(app_main.lyric_align_service, "is_available", lambda: True)
    monkeypatch.setattr(
        app_main.lyric_align_service, "get_emissions_path",
        lambda v: type("P", (), {"exists": lambda self: False})(),
    )
    monkeypatch.setattr(app_main, "_next_playlist_download", 0.0)
    _reset_state()
    app_main._remember_playlists([
        {"songs": [{"video_id": "new00000001"}, {"video_id": "cached00001"},
                   {"video_id": "karaoke0001", "is_karaoke": True}]}
    ])
    try:
        app_main._prepare_playlist_song()
        assert calls == [("download", "new00000001")]
        # Right after a download, the next download waits; cached songs go on meanwhile.
        app_main._prepare_playlist_song()
        assert calls[-1] == ("separate", "cached00001")
        separated.add("cached00001")
        app_main._prepare_playlist_song()
        assert calls[-1] == ("listen", "cached00001")
        n = len(calls)
        monkeypatch.setattr(app_main, "ai_is_busy", lambda: True)  # the room comes first
        app_main._prepare_playlist_song()
        assert len(calls) == n
        # Playlist songs are never pruned from the cache.
        assert "karaoke0001" in app_main._playlist_songs
    finally:
        app_main._remember_playlists([])


def test_a_song_youtube_wont_give_us_is_not_downloaded_again_by_separation(monkeypatch):
    """After "confirm you're not a bot" only the prefetch, with its growing waits, may try
    again: separating a song that isn't downloaded would download it every 2 s."""
    calls: list[tuple[str, str]] = []
    cached = {"cached00001"}
    monkeypatch.setattr(app_main, "prefetch_media", lambda v: calls.append(("download", v)))
    monkeypatch.setattr(app_main, "_queue_ai", lambda v, background=False: calls.append(("separate", v)))
    monkeypatch.setattr(app_main, "is_media_cached", lambda v: v in cached)
    _reset_state()
    state.listen_mode = False
    state.queue = [
        {"video_id": "blocked0001", "title": "a"},
        {"video_id": "cached00001", "title": "b"},
    ]
    app_main._prepare_upcoming()
    assert ("download", "blocked0001") in calls
    assert ("separate", "blocked0001") not in calls
    assert ("separate", "cached00001") in calls
    cached.add("blocked0001")  # the prefetch got it at last
    app_main._prepare_upcoming()
    assert ("separate", "blocked0001") in calls
    _reset_state()


def test_room_songs_are_separated_before_playlist_songs(monkeypatch, tmp_path):
    from app import ai_vocal_service as av

    monkeypatch.setattr(av, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(av, "_priority_provider", None)
    for v in ("playlist001", "roomsong001"):
        (tmp_path / f"{v}.mp4").write_bytes(b"x")
    monkeypatch.setattr(av, "_jobs", {"playlist001": {"background": True}, "roomsong001": {}})
    assert av._pick_job() == "roomsong001"


def test_two_workers_separate_different_chunks_and_finish_once(monkeypatch, tmp_path):
    import asyncio
    import threading
    import time as _t

    from app import ai_vocal_service as av

    monkeypatch.setattr(av, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(av, "is_ai_available", lambda: True)
    monkeypatch.setattr(av, "load_manifest", lambda _v: None)
    monkeypatch.setattr(av, "_priority_provider", None)
    monkeypatch.setattr(av, "_worker_count", lambda: 2)
    monkeypatch.setattr(av, "_save_manifest", lambda *_a: None)
    monkeypatch.setattr(av, "_finalize_sync", lambda *_a: None)
    (tmp_path / "songsong001.mp4").write_bytes(b"x")

    async def fake_media(_v):
        return tmp_path / "songsong001.mp4"

    def fake_prepare(_v, _p, job):
        job["audio"] = None
        job["manifest"] = {"chunks": [{"index": i, "start": i, "end": i + 1} for i in range(5)]}

    seen: list[tuple[int, int]] = []
    running = {"now": 0, "max": 0}
    lock = threading.Lock()

    def fake_separate(_a, chunk, _last, _i, _v, slot):
        with lock:
            running["now"] += 1
            running["max"] = max(running["max"], running["now"])
        _t.sleep(0.05)
        with lock:
            running["now"] -= 1
        seen.append((chunk["index"], slot))
        return []

    monkeypatch.setattr(av, "ensure_media_cached", fake_media)
    monkeypatch.setattr(av, "_prepare_job_sync", fake_prepare)
    monkeypatch.setattr(av, "_separate_chunk_sync", fake_separate)
    monkeypatch.setattr(av, "_jobs", {})
    monkeypatch.setattr(av, "_worker_tasks", {})
    ready: list[str] = []

    async def main():
        async def on_ready(v):
            ready.append(v)

        av.trigger_ai_separation("songsong001", on_ready=on_ready)
        for _ in range(200):
            if not av._worker_tasks:
                break
            await asyncio.sleep(0.02)

    asyncio.run(main())
    assert sorted(i for i, _s in seen) == [0, 1, 2, 3, 4]  # each chunk exactly once
    assert {s for _i, s in seen} == {0, 1} and running["max"] == 2  # really two at once
    assert ready == ["songsong001"]  # finished once


def test_queue_rows_say_what_is_being_done_to_get_each_song_ready(monkeypatch, tmp_path):
    """Download, separate (chunks done of all), listen, check lyrics, ready: one step per
    room song in the state the pages get. Songs far down wait until they come near."""
    downloads = {"dl000000001": ("downloading", 0), "retry000001": ("retry", 170)}
    manifests = {
        "sep00000001": {"complete": False, "chunks": [{"done": True}, {"done": False}, {"done": False}]},
        "lis00000001": {"complete": True, "chunks": []},
        "lyr00000001": {"complete": True, "chunks": []},
        "rdy00000001": {"complete": True, "chunks": []},
    }
    heard = {"lyr00000001", "rdy00000001"}
    monkeypatch.setattr(app_main, "download_state", lambda v: downloads.get(v, None if v in manifests or v == "kar00000001" else ("waiting", 0)))
    monkeypatch.setattr(app_main, "load_manifest", lambda v: manifests.get(v))
    monkeypatch.setattr(app_main, "is_ai_available", lambda: True)
    monkeypatch.setattr(app_main.lyric_align_service, "is_available", lambda: True)
    monkeypatch.setattr(
        app_main.lyric_align_service, "get_emissions_path",
        lambda v: type("P", (), {"exists": lambda self, v=v: v in heard})(),
    )
    _reset_state()
    state.listen_mode = False
    ids = ["dl000000001", "retry000001", "sep00000001", "lis00000001", "lyr00000001",
           "rdy00000001", "kar00000001", "far00000001"]
    state.queue = [{"video_id": v, "title": v, "is_karaoke": v == "kar00000001"} for v in ids]
    state.subtitle_status["rdy00000001"] = "synced"
    prep = app_main._room_prep()
    assert prep["dl000000001"] == {"step": "download", "wait": 0}
    assert prep["retry000001"] == {"step": "retry", "wait": 170}
    assert prep["sep00000001"] == {"step": "separate", "done": 1, "total": 3}
    assert prep["lis00000001"] == {"step": "listen"}
    assert prep["lyr00000001"] == {"step": "lyrics"}
    assert prep["rdy00000001"] == {"step": "ready"}
    assert prep["kar00000001"] == {"step": "ready"}  # karaoke clips: downloaded is ready
    assert prep["far00000001"] == {"step": "later"}
    state.prep_status = prep
    assert state.snapshot()["prep_status"]["sep00000001"]["done"] == 1
    state.subtitle_status.pop("rdy00000001", None)
    state.prep_status = {}
    _reset_state()


def test_songs_played_and_still_downloaded_can_be_played_again(monkeypatch):
    _reset_state()
    client = TestClient(app)
    _login_host(client)
    cached = {"played00001", "played00002"}
    monkeypatch.setattr(app_main, "is_media_cached", lambda v: v in cached)
    for vid, title in (("played00001", "first"), ("played00002", "second"), ("gone0000001", "pruned")):
        client.post("/api/queue/add", json={"video_id": vid, "title": title, "channel": "c",
                                            "duration": 200, "duration_text": "3:20", "is_guest": True})
    assert client.get("/api/library").json()["songs"] == []  # queued, not played yet
    titles = {"played00001": "first", "played00002": "second", "gone0000001": "pruned"}
    for vid in ("played00001", "gone0000001", "played00002"):
        state.current_song = {"video_id": vid, "queue_id": f"q-{vid}", "title": titles[vid]}
        app_main._note_song_played()
        app_main._note_song_played()  # same song still playing: counted once
    songs = client.get("/api/library").json()["songs"]
    assert [s["title"] for s in songs] == ["second", "first"]  # last played first; pruned left out
    assert songs[0]["plays"] == 1 and songs[0]["duration_text"] == "3:20"
    assert TestClient(app).get("/api/library").status_code in (401, 403)
    _reset_state()


def test_host_marks_a_songs_subtitles_wrong_and_lyrics_reload(monkeypatch):
    from app import youtube_service as ys

    _reset_state()
    seen = []

    async def fake_get(video_id, lang=None, lrc_id=None):
        seen.append(ys.bad_subtitle_sources(video_id))
        return {"video_id": video_id, "has_subtitles": False, "source_key": None, "lines": []}

    monkeypatch.setattr(app_main, "get_subtitles", fake_get)
    events = []

    async def fake_broadcast(msg=None):
        events.append(msg)

    monkeypatch.setattr(state, "broadcast", fake_broadcast)
    state.current_song = {"video_id": "markbad0001", "queue_id": "q1", "title": "x"}
    state.lyrics["lrc_id"] = 123
    guest = TestClient(app)
    assert guest.post("/api/subtitles/markbad0001/bad", json={"source_key": "lrclib:123"}).status_code in (401, 403)
    host = TestClient(app)
    _login_host(host)
    resp = host.post("/api/subtitles/markbad0001/bad", json={"source_key": "lrclib:123"})
    assert resp.status_code == 200 and resp.json()["lines"] == 0
    assert seen[-1] == ["lrclib:123"]
    assert state.lyrics["lrc_id"] is None  # the hand-picked LRC was the wrong one
    assert {"type": "ai_vocal_ready", "video_id": "markbad0001"} in events  # Stage reloads lyrics
    host.delete("/api/subtitles/markbad0001/bad")
    assert seen[-1] == []
    _reset_state()


def test_host_sees_whether_ytdlp_is_the_newest(monkeypatch):
    from app import ytdlp_version as yv

    async def fake_latest(force=False):
        return "2099.1.1"

    monkeypatch.setattr(yv, "latest_version", fake_latest)
    monkeypatch.setattr(yv, "installed_version", lambda: "2026.12.06")
    monkeypatch.setattr(yv, "loaded_version", lambda: "2026.12.06")
    assert TestClient(app).get("/api/system/ytdlp").status_code in (401, 403)
    assert TestClient(app).post("/api/system/ytdlp/update").status_code in (401, 403)
    host = TestClient(app)
    _login_host(host)
    st = host.get("/api/system/ytdlp").json()
    assert st["outdated"] and not st["restart_needed"] and st["latest"] == "2099.1.1"
    monkeypatch.setattr(yv, "installed_version", lambda: "2099.1.1")  # updated on disk
    st = host.get("/api/system/ytdlp").json()
    assert not st["outdated"] and st["restart_needed"]


def test_host_turns_off_sharper_pictures_for_songs_already_downloaded(tmp_path, monkeypatch):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(ys, "_picture_upgrades", True)
    monkeypatch.setattr(ys, "_video_height", 1080)
    monkeypatch.setattr(ys, "is_media_cached", lambda _v: True)
    monkeypatch.setattr(ys, "cached_video_height", lambda _v: 360)
    monkeypatch.setattr(ys, "_read_sidecar", lambda _v: {})
    assert ys.wants_sharper_picture("oldsong0001")
    assert TestClient(app).post("/api/video-quality", json={"upgrades": False}).status_code in (401, 403)
    host = TestClient(app)
    _login_host(host)
    snap = host.post("/api/video-quality", json={"upgrades": False}).json()
    assert snap["picture_upgrades"] is False and snap["video_height"] == 1080
    assert not ys.wants_sharper_picture("oldsong0001")
    assert json.loads((tmp_path / "settings.json").read_text())["picture_upgrades"] is False
    assert host.post("/api/video-quality", json={"upgrades": True}).json()["picture_upgrades"] is True


def test_host_turns_live_upscaling_of_coarse_videos_off_and_on(tmp_path, monkeypatch):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(ys, "_picture_sharpen", True)
    assert TestClient(app).post("/api/video-quality", json={"sharpen": False}).status_code in (401, 403)
    host = TestClient(app)
    _login_host(host)
    assert host.get("/api/state").json()["picture_sharpen"] is True  # on unless turned off
    snap = host.post("/api/video-quality", json={"sharpen": False}).json()
    assert snap["picture_sharpen"] is False
    assert json.loads((tmp_path / "settings.json").read_text())["picture_sharpen"] is False
    assert host.post("/api/video-quality", json={"sharpen": True}).json()["picture_sharpen"] is True


def test_lyric_lead_out_of_range_is_refused():
    _reset_state()
    host_client = TestClient(app)
    _login_host(host_client)
    assert host_client.post("/api/lyrics", json={"lead_ms": 2000}).status_code == 422
    assert host_client.post("/api/lyrics", json={"lead_ms": -50}).status_code == 422


def test_eq_punch_preset():
    _reset_state()
    host_client = TestClient(app)
    _login_host(host_client)
    res = host_client.post("/api/audio-fx", json={"eq_preset": "punch", "eq_bands": [5, -3, 0, 3, 3]})
    assert res.status_code == 200
    fx = host_client.get("/api/state").json()["audio_fx"]
    assert fx["eq_preset"] == "punch"
    assert fx["eq_bands"] == [5.0, -3.0, 0.0, 3.0, 3.0]


def test_eq_profiles_save_apply_delete():
    _reset_state()
    host_client = TestClient(app)
    _login_host(host_client)
    host_client.post("/api/audio-fx", json={"eq_preset": "custom", "eq_bands": [3, -1, 0, 4, 2]})
    res = host_client.post("/api/eq-profiles", json={"name": "  ห้องใหญ่  "})
    assert res.status_code == 200
    body = res.json()
    [profile] = body["eq_profiles"]
    assert profile["name"] == "ห้องใหญ่" and profile["bands"] == [3.0, -1.0, 0.0, 4.0, 2.0]
    assert body["audio_fx"]["eq_preset"] == f"profile:{profile['id']}"

    host_client.post("/api/audio-fx", json={"eq_preset": "flat", "eq_bands": [0, 0, 0, 0, 0]})
    applied = host_client.post(f"/api/eq-profiles/{profile['id']}/apply").json()
    assert applied["audio_fx"]["eq_bands"] == [3.0, -1.0, 0.0, 4.0, 2.0]

    # Same name (any case) replaces the bands instead of adding a second profile.
    again = host_client.post("/api/eq-profiles", json={"name": "ห้องใหญ่", "bands": [1, 1, 1, 1, 1]}).json()
    assert len(again["eq_profiles"]) == 1 and again["eq_profiles"][0]["bands"] == [1.0] * 5

    gone = host_client.delete(f"/api/eq-profiles/{profile['id']}").json()
    assert gone["eq_profiles"] == []
    assert gone["audio_fx"]["eq_preset"] == "custom"  # still sounds the same
    assert gone["audio_fx"]["eq_bands"] == [1.0] * 5
    assert host_client.delete(f"/api/eq-profiles/{profile['id']}").status_code == 404
    assert host_client.post("/api/eq-profiles", json={"name": "   "}).status_code == 400


def test_eq_profiles_need_host():
    client = TestClient(app)
    assert client.post("/api/eq-profiles", json={"name": "x"}).status_code == 401


def test_search_lists_songs_on_this_machine_first_then_youtube(monkeypatch):
    asked = []

    async def fake_youtube(q, mode="auto"):
        asked.append((q, mode))
        return {"query": q, "mode": mode, "has_karaoke_match": False, "results": [
            {"video_id": "fromyoutube", "title": "ปาก (cover)", "is_karaoke": False},
            {"video_id": "local000002", "title": "ปาก - The Yers (Official MV)", "is_karaoke": False},
            {"video_id": "downloaded1", "title": "ปาก live", "is_karaoke": False},
        ]}

    cached = {"local000001", "local000002", "downloaded1"}
    monkeypatch.setattr(app_main, "search_songs", fake_youtube)
    monkeypatch.setattr(app_main, "is_media_cached", lambda v: v in cached)
    lib = app_main.library
    for vid, title, kar in (
        ("local000001", "ปาก (Karaoke)", True),
        ("local000002", "ปาก - The Yers (Official MV)", False),
    ):
        lib.record({"video_id": vid, "title": title, "channel": "The Yers", "is_karaoke": kar}, played=True)
    client = TestClient(app)

    r = client.get("/api/search", params={"q": "ปาก the  yers"}).json()
    assert asked == [("ปาก the  yers", "auto")]  # YouTube is always searched too
    # Ours first, then YouTube's already downloaded, then the rest; no song twice.
    assert [s["video_id"] for s in r["results"]] == ["local000001", "local000002", "downloaded1", "fromyoutube"]
    assert [s["on_machine"] for s in r["results"]] == [True, True, True, False]
    assert r["on_machine"] == 3

    async def youtube_down(q, mode="auto"):
        raise RuntimeError("blocked")

    monkeypatch.setattr(app_main, "search_songs", youtube_down)
    r = client.get("/api/search", params={"q": "ปาก"}).json()  # ours still show
    assert r["youtube_failed"] and [s["video_id"] for s in r["results"]] == ["local000001", "local000002"]
    assert client.get("/api/search", params={"q": "เพลงอื่น"}).status_code == 502


def test_search_badges_use_lyrics_kept_from_an_earlier_play(monkeypatch, tmp_path):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    state.subtitle_status.pop("keptlyr0001", None)
    ys._save_lyrics(("keptlyr0001", None, None, "en"), {"has_subtitles": True, "source": "youtube_manual"})

    async def no_lrclib(*_a, **_k):
        raise AssertionError("LRCLIB asked although the lyrics are kept")

    monkeypatch.setattr(app_main, "search_lrclib", no_lrclib)
    r = TestClient(app).post("/api/lyrics/check", json={"songs": [{"video_id": "keptlyr0001", "title": "x"}]})
    assert r.json()["status"] == {"keptlyr0001": "yt"}


@pytest.mark.parametrize(
    "query",
    [
        "ด้วยรักและปลาทู",      # as written
        "ด้วยรัก และ ปลาทู",    # spaces between words
        "ด้วยรักแ ละปลาทู",     # a space in the wrong place
        "ดวยรักและปลาทู",       # tone mark left out
        "ด้วยรักและปลาทุ",      # one letter wrong
        "มอส ปฏิภาน",           # artist, one letter wrong
        "MOSS",                 # case, and the channel's name
    ],
)
def test_search_on_this_machine_forgives_spaces_and_typos(query):
    from app.library_service import Library

    lib = Library(app_main.library.path)
    lib.record({"video_id": "pla00000001", "title": "ด้วยรักและปลาทู - มอส ปฏิภาณ", "channel": "Moss"}, played=True)
    lib.record({"video_id": "other000001", "title": "บุษบา - นิโคล เทริโอ", "channel": "RS"}, played=True)
    assert [s["video_id"] for s in lib.search(query, lambda _v: True)] == ["pla00000001"]


def test_search_on_this_machine_lists_exact_matches_before_typo_matches():
    from app.library_service import Library

    lib = Library(app_main.library.path)
    lib.record({"video_id": "typo0000001", "title": "ฮันโหล", "channel": "c"}, played=True)
    lib.record({"video_id": "exact000001", "title": "ฮัลโหล", "channel": "c"}, played=True)
    assert [s["video_id"] for s in lib.search("ฮัลโหล", lambda _v: True)] == ["exact000001", "typo0000001"]
    assert lib.search("xyzxyz", lambda _v: True) == []
    assert lib.search("ลโ", lambda _v: True) != []  # short words: as typed, no typos allowed


def _song_on_stage(singer="Ann", duration=200.0, position=0.0):
    _reset_state()
    state.guest_feedback_enabled = True
    state._feedback_queue_id = None  # a new song: no reactions or votes yet
    state._rating_announced = None
    state.current_song = {"video_id": "rate0000001", "queue_id": "q-rate", "title": "เพลง",
                          "requested_by": singer, "duration": duration}
    state.playback.update({"is_playing": False, "position": position, "duration": duration})


def test_guest_reactions_reach_the_stage_and_are_limited(monkeypatch):
    sent = []

    async def capture(msg=None):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast", capture)
    monkeypatch.setattr(app_main, "_reaction_buckets", {})
    _song_on_stage()
    client = TestClient(app)
    assert client.post("/api/react", json={"emoji": "👏", "name": "Bo"}).status_code == 200
    assert sent[-1] == {"type": "reaction", "emoji": "👏", "name": "Bo", "queue_id": "q-rate"}
    assert client.post("/api/react", json={"emoji": "💩"}).status_code == 409  # not one offered
    codes = [client.post("/api/react", json={"emoji": "🔥"}).status_code for _ in range(10)]
    assert 429 in codes  # a held finger doesn't fill the screen
    state.guest_feedback_enabled = False
    monkeypatch.setattr(app_main, "_reaction_buckets", {})
    assert client.post("/api/react", json={"emoji": "👏"}).status_code == 403
    _reset_state()


def test_guest_stars_in_the_last_minute_go_beside_the_singing_score(monkeypatch):
    sent = []

    async def capture(msg=None):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast", capture)
    _song_on_stage(position=30.0)
    client = TestClient(app)
    vote = {"queue_id": "q-rate", "device": "device-aaaa", "stars": 5, "name": "Bo"}
    assert client.post("/api/vote", json=vote).status_code == 409  # not the last minute yet
    state.playback["position"] = 150.0
    assert state.snapshot()["guest_feedback"]["rating_open"] is True
    assert client.post("/api/vote", json=vote).json()["votes"] == 1
    assert client.post("/api/vote", json={**vote, "stars": 4}).json()["votes"] == 1  # changed, not added
    assert client.post("/api/vote", json={**vote, "device": "device-bbbb", "stars": 3}).json()["votes"] == 2
    assert client.post("/api/vote", json={**vote, "device": "device-cccc", "name": "ann "}).status_code == 403  # the singer
    assert client.post("/api/vote", json={**vote, "queue_id": "q-old"}).status_code == 409  # a song already over
    asyncio.run(state.add_reaction("👏"))
    event = asyncio.run(state.trigger_auto_score("q-rate"))
    assert event["guest_rating"] == {"average": 3.5, "votes": 2}
    assert 80 <= event["score"] <= 100  # both: shown side by side
    assert event["reactions"] == {"👏": 1}

    # with the singing score turned off, only the guests' stars
    _song_on_stage(position=150.0)
    state.auto_score_enabled = False
    client.post("/api/vote", json={**vote, "queue_id": "q-rate", "device": "device-dddd"})
    event = asyncio.run(state.trigger_auto_score("q-rate"))
    assert "guest_rating" in event and "score" not in event
    _reset_state()


def test_with_no_guest_stars_the_random_score_stays_as_before(monkeypatch):
    async def capture(msg=None):
        pass

    monkeypatch.setattr(state, "broadcast", capture)
    _song_on_stage(position=190.0)
    event = asyncio.run(state.trigger_auto_score("q-rate"))
    assert 80 <= event["score"] <= 100 and "guest_rating" not in event
    _song_on_stage(position=190.0)
    state.auto_score_enabled = False
    assert asyncio.run(state.trigger_auto_score("q-rate")) is None  # nothing to show
    _reset_state()


def test_rating_open_is_announced_once_per_song(monkeypatch):
    sent = []

    async def capture(msg=None):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast", capture)
    _song_on_stage(position=100.0)
    asyncio.run(state.announce_rating_if_open())
    assert sent == []
    state.playback["position"] = 145.0
    asyncio.run(state.announce_rating_if_open())
    asyncio.run(state.announce_rating_if_open())
    assert len(sent) == 1 and sent[0]["guest_feedback"]["rating_open"] is True
    state.playback["position"] = 50.0  # the host seeks back: stars close again
    asyncio.run(state.announce_rating_if_open())
    state.playback["position"] = 160.0  # and the last minute comes again
    asyncio.run(state.announce_rating_if_open())
    assert [m["guest_feedback"]["rating_open"] for m in sent] == [True, False, True]
    _reset_state()


def test_host_turns_guest_feedback_off():
    client = TestClient(app)
    assert client.post("/api/guest-feedback-settings", json={"enabled": False}).status_code in (401, 403)
    _login_host(client)
    assert client.post("/api/guest-feedback-settings", json={"enabled": False}).json()["guest_feedback"]["enabled"] is False
    assert client.post("/api/guest-feedback-settings", json={"enabled": True}).json()["guest_feedback"]["enabled"] is True

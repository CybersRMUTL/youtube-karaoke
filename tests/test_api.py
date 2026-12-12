"""Integration tests for FastAPI routes, Host auth, queue, audio FX, and WebSocket sync."""

from fastapi.testclient import TestClient

from app.auth import get_host_pin
from app.main import app, state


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
            "pitch_semitones": 0,
            "eq_preset": "bass",
            "eq_bands": [7.0, 4.0, 0.0, 1.0, 2.0],
            "audio_enhance": True,
        }
    )
    state.lyrics.update({"mode": "auto", "lang": None, "offset_ms": 0})
    state.guest_requests_enabled = True
    state.auto_score_enabled = True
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


def test_multi_stage_master_follower_sync():
    _reset_state()
    client = TestClient(app)
    with client.websocket_connect("/ws") as ws1:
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

    res_vol = host_client.post("/api/audio-fx", json={"sfx_volume": 1.35})
    assert res_vol.status_code == 200
    assert res_vol.json()["audio_fx"]["sfx_volume"] == 1.35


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
    # Missing instrumental returns 404
    assert client.get("/api/instrumental/nonexistent1").status_code == 404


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

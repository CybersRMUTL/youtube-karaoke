"""Control can send every Stage screen to full screen, and sees which ones are."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.auth import get_host_pin
from app.main import app


def _host(c: TestClient) -> None:
    assert c.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 200


def _next_of(ws, kind: str) -> dict:
    for _ in range(20):
        msg = ws.receive_json()
        if msg.get("type") == kind:
            return msg
    raise AssertionError(f"no {kind} message")


def test_full_screen_reaches_the_stage_and_its_answer_reaches_control():
    with TestClient(app) as c:
        _host(c)
        with c.websocket_connect("/ws") as stage:
            _next_of(stage, "state")  # on connecting
            stage.send_json({"type": "register_stage"})
            _next_of(stage, "stage_role")
            snap = _next_of(stage, "state")
            assert snap["stage_screens"]["count"] >= 1

            c.post("/api/queue/add", json={"video_id": "abcdefghijk", "title": "เพลงในคิว"})
            _next_of(stage, "state")
            resp = c.post("/api/stage/fullscreen", json={"enter": True})
            assert resp.status_code == 200
            # Control draws every answer as the room: the queue must still be in it.
            assert resp.json()["type"] == "state" and len(resp.json()["queue"]) >= 1
            assert _next_of(stage, "stage_fullscreen") == {"type": "stage_fullscreen", "enter": True}

            stage.send_json({"type": "stage_screen", "fullscreen": False, "waiting_tap": True})
            assert _next_of(stage, "state")["stage_screens"]["waiting_tap"] == 1

            stage.send_json({"type": "stage_screen", "fullscreen": True})
            snap = _next_of(stage, "state")
            assert snap["stage_screens"]["fullscreen"] == snap["stage_screens"]["count"]
            assert snap["stage_screens"]["waiting_tap"] == 0
        assert c.get("/api/state").json()["stage_screens"]["count"] == 0


def test_guests_cannot_send_the_stage_to_full_screen():
    with TestClient(app) as c:
        assert c.post("/api/stage/fullscreen", json={"enter": True}).status_code == 401

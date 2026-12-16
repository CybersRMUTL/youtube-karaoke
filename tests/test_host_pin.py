"""The host PIN and logins survive a restart; only "เปลี่ยน PIN" (or deleting the file)
makes a new PIN, and then every other device has to log in again."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app import auth
from app.main import app


def restart(monkeypatch):
    """What a new server process sees: nothing in memory, only the files."""
    monkeypatch.setattr(auth, "_HOST_PIN", None)
    monkeypatch.setattr(auth, "_SECRET_KEY", None)


def test_pin_and_logins_survive_a_restart(monkeypatch):
    monkeypatch.delenv("KARAOKE_ADMIN_PIN", raising=False)
    pin = auth.get_host_pin()
    assert pin.isdigit() and len(pin) == 6
    assert oct(auth.PIN_PATH.stat().st_mode & 0o777) == "0o600"
    session = auth.create_session_token()
    remember = auth.create_remember_token()
    restart(monkeypatch)
    assert auth.get_host_pin() == pin
    assert auth.verify_session_token(session)
    assert auth.verify_remember_token(remember)


def test_deleting_the_pin_file_makes_a_new_one(monkeypatch):
    monkeypatch.delenv("KARAOKE_ADMIN_PIN", raising=False)
    pin = auth.get_host_pin()
    auth.PIN_PATH.unlink()
    restart(monkeypatch)
    monkeypatch.setattr(auth, "_new_pin", lambda old="": "246810")
    assert auth.get_host_pin() == "246810" != pin


def test_env_pin_wins_and_cannot_be_changed_here(monkeypatch):
    monkeypatch.setenv("KARAOKE_ADMIN_PIN", "135790")
    assert auth.get_host_pin() == "135790"
    assert not auth.PIN_PATH.exists()
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"pin": "135790"}).status_code == 200
    assert client.post("/api/auth/pin").status_code == 409
    assert auth.get_host_pin() == "135790"


def test_change_pin_logs_out_everyone_else(monkeypatch):
    monkeypatch.delenv("KARAOKE_ADMIN_PIN", raising=False)
    old = auth.get_host_pin()
    mine, other = TestClient(app), TestClient(app)
    assert mine.post("/api/auth/login", json={"pin": old, "remember": True}).status_code == 200
    assert other.post("/api/auth/login", json={"pin": old, "remember": True}).status_code == 200

    res = mine.post("/api/auth/pin")
    assert res.status_code == 200
    new = res.json()["pin"]
    assert new != old and res.json()["remembered"] is True
    assert auth.PIN_PATH.read_text() == new

    assert mine.get("/api/auth/remember").status_code == 200  # this device stays in
    assert other.get("/api/auth/remember").status_code == 401  # session and remember both gone
    assert other.post("/api/auth/login", json={"pin": old}).status_code == 401
    assert other.post("/api/auth/login", json={"pin": new}).status_code == 200

    restart(monkeypatch)  # and the new PIN is the one kept for later starts
    assert auth.get_host_pin() == new
    assert mine.get("/api/auth/remember").status_code == 200


def test_changing_the_pin_needs_a_login():
    assert TestClient(app).post("/api/auth/pin").status_code == 401

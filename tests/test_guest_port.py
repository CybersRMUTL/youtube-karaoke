"""The extra port for guests (karaoke --guest-port 80): only the request page there, and
the QR code / join link point at it."""

import json
import socket

from fastapi.testclient import TestClient

from app import main as app_main
from app import serve
from app.auth import get_host_pin
from app.main import app

# TestClient's requests arrive on port 80 of "testserver", so guest port 80 is "this port".


def _host(client: TestClient) -> None:
    assert client.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 200


def test_join_link_points_at_the_guest_port(monkeypatch):
    monkeypatch.setenv("KARAOKE_GUEST_PORT_OPEN", "80")
    assert app_main._page_url("join").endswith("/join")
    assert ":" not in app_main._page_url("join").split("//", 1)[1]  # no :80 to type
    monkeypatch.setenv("KARAOKE_GUEST_PORT_OPEN", "8080")
    assert app_main._page_url("join").endswith(":8080/join")
    monkeypatch.setenv("KARAOKE_GUEST_PORT_OPEN", "0")
    assert ":8080" not in app_main._page_url("join")


def test_guest_port_serves_only_the_request_page(monkeypatch):
    host = TestClient(app)
    _host(host)  # signed in on the main port first
    monkeypatch.setenv("KARAOKE_GUEST_PORT_OPEN", "80")
    for page in ("/", "/control", "/stage"):
        res = host.get(page, follow_redirects=False)
        assert res.status_code == 307 and res.headers["location"] == "/join"
    assert host.get("/join").status_code == 200
    assert host.get("/api/state").status_code == 200  # what the request page uses
    assert host.get("/ca.crt", follow_redirects=False).status_code == 307
    # The host's cookie counts for nothing here, and sign-in isn't offered
    assert host.post("/api/video-quality", json={"sharpen": True}).status_code == 401
    assert host.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 404
    monkeypatch.setenv("KARAOKE_GUEST_PORT_OPEN", "8080")  # requests on 80 are the main port
    assert host.post("/api/video-quality", json={"sharpen": True}).status_code == 200


def test_host_saves_the_guest_port_for_the_next_start(tmp_path, monkeypatch):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setenv("KARAOKE_PORT", "8000")
    monkeypatch.delenv("KARAOKE_GUEST_PORT_OPEN", raising=False)
    assert TestClient(app).post("/api/system/guest-port", json={"port": 80}).status_code == 401
    host = TestClient(app)
    _host(host)
    st = host.post("/api/system/guest-port", json={"port": 80}).json()
    assert st["saved"] == 80 and st["open"] == 0
    assert json.loads((tmp_path / "settings.json").read_text())["guest_port"] == 80
    assert host.post("/api/system/guest-port", json={"port": 8000}).status_code == 400
    assert host.post("/api/system/guest-port", json={"port": 70000}).status_code == 422
    assert host.post("/api/system/guest-port", json={"port": 0}).json()["saved"] == 0


def test_saved_guest_port_and_env(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "_SETTINGS", tmp_path / "settings.json")
    monkeypatch.delenv("KARAOKE_GUEST_PORT", raising=False)
    assert serve.saved_guest_port() == 0
    (tmp_path / "settings.json").write_text(json.dumps({"guest_port": 80}))
    assert serve.saved_guest_port() == 80
    monkeypatch.setenv("KARAOKE_GUEST_PORT", "9090")
    assert serve.saved_guest_port() == 9090


def test_guest_port_busy_or_same_as_main_is_skipped_not_moved(capsys):
    assert serve._guest_server(["127.0.0.1"], 8000, {}, avoid={8000, 8443}) is None
    assert serve._guest_server(["127.0.0.1"], 8090, {8090: {123}}, avoid={8000}) is None
    assert "8090" in capsys.readouterr().err


def test_low_port_refused_on_one_address_opens_on_every_network(monkeypatch):
    tried = []

    def fake_bind(hosts, port):
        tried.append(list(hosts))
        if hosts != ["0.0.0.0"]:
            raise PermissionError(13, "Permission denied")
        return [socket.socket()]

    monkeypatch.setattr(serve, "_bind", fake_bind)
    socks = serve._bind_guest(["192.168.1.5", "127.0.0.1"], 80)
    assert tried == [["192.168.1.5", "127.0.0.1"], ["0.0.0.0"]]
    for s in socks:
        s.close()


def test_guest_server_opens_a_free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    got = serve._guest_server(["127.0.0.1"], free, {}, avoid={8000})
    assert got is not None and got[2] == free
    for s in got[1]:
        s.close()


def test_karaoke_command_hands_guest_port_to_the_server():
    from app.cli import only_serve_options

    assert only_serve_options(["--guest-port", "80"])
    assert only_serve_options(["--port", "8000", "--guest-port=80"])

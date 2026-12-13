"""The `karaoke` command (app/cli.py): port and option parsing, and stopping only our server."""
from __future__ import annotations

from app import cli


def test_port_from_arguments():
    assert cli.port_from([], 8000) == 8000
    assert cli.port_from(["--port", "8080"], 8000) == 8080
    assert cli.port_from(["--port=9000"], 8000) == 9000
    assert cli.port_from(["--port", "1", "--port=2"], 8000) == 2  # last one wins


def test_only_serve_options():
    assert cli.only_serve_options([])
    assert cli.only_serve_options(["--port", "8080", "--https-port", "0", "--host=0.0.0.0"])
    assert not cli.only_serve_options(["--reload"])
    assert not cli.only_serve_options(["--port", "8080", "--reload"])


def test_is_ours():
    assert cli.is_ours("/x/.venv/bin/python -m app.serve --port 8000")
    assert cli.is_ours("python.exe -m uvicorn app.main:app --reload")
    assert not cli.is_ours("python3 -m http.server 8000")


def test_stop_leaves_another_program_alone(monkeypatch):
    killed = []
    monkeypatch.setattr(cli, "listening_pids", lambda _port: {111})
    monkeypatch.setattr(cli, "command_line", lambda _pid: "nginx: master process")
    monkeypatch.setattr(cli, "_kill", lambda pids, force: killed.append(pids))
    assert cli.stop_server(8000) is False
    assert killed == []


def test_stop_ends_our_server_and_its_reloader(monkeypatch):
    killed = []
    alive = {"up": True}
    monkeypatch.setattr(cli, "listening_pids", lambda _port: {200} if alive["up"] else set())
    monkeypatch.setattr(
        cli, "command_line",
        lambda pid: {200: "python -m uvicorn app.main:app --reload", 150: "python -m uvicorn app.main:app --reload"}.get(pid, ""),
    )
    monkeypatch.setattr(cli, "parent_pid", lambda pid: 150 if pid == 200 else None)

    def kill(pids, force):
        killed.append((sorted(pids), force))
        alive["up"] = False

    monkeypatch.setattr(cli, "_kill", kill)
    assert cli.stop_server(8000) is True
    assert killed == [([150, 200], False)]  # asked to quit, no force needed


def test_stop_with_nothing_on_the_port(monkeypatch):
    monkeypatch.setattr(cli, "listening_pids", lambda _port: set())
    assert cli.stop_server(8000) is True


def test_stop_command_does_not_start(monkeypatch):
    started = []
    monkeypatch.setattr(cli, "stop_server", lambda port: True)
    monkeypatch.setattr(cli, "_start", lambda args, port: started.append(port) or 0)
    assert cli.main(["stop", "--port", "8123"]) == 0
    assert started == []
    assert cli.main(["--port", "8123"]) == 0
    assert started == [8123]


def test_windows_netstat_parsing(monkeypatch):
    monkeypatch.setattr(cli, "WINDOWS", True)
    netstat = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:8000           0.0.0.0:0              LISTENING       4242
  TCP    0.0.0.0:18000          0.0.0.0:0              LISTENING       77
  TCP    [::]:8000              [::]:0                 LISTENING       4242
  TCP    192.168.1.5:8000       192.168.1.9:51000      ESTABLISHED     4242
"""
    monkeypatch.setattr(cli, "_run", lambda cmd: netstat)
    assert cli.listening_pids(8000) == {4242}

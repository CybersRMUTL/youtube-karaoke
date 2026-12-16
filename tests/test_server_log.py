"""The server's output goes to the terminal and to .cache/logs/karaoke.log."""
from __future__ import annotations

import io
import sys

from app import server_log


def test_output_goes_to_the_screen_and_the_file(tmp_path, monkeypatch):
    screen_out, screen_err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", screen_out)
    monkeypatch.setattr(sys, "stderr", screen_err)
    path = tmp_path / "logs" / "karaoke.log"
    assert server_log.start(path) == path
    print("[YouTube] hello")
    print("INFO: Finished server process", file=sys.stderr)
    assert "[YouTube] hello" in screen_out.getvalue()
    assert "Finished server process" in screen_err.getvalue()
    text = path.read_text()
    assert "[YouTube] hello" in text and "Finished server process" in text
    assert server_log.start(path) == path  # a second start doesn't wrap twice


def test_a_big_log_starts_again(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    monkeypatch.setattr(server_log, "_MAX_BYTES", 10)
    path = tmp_path / "karaoke.log"
    path.write_text("x" * 100)
    server_log.start(path)
    assert (tmp_path / "karaoke.log.1").read_text() == "x" * 100
    assert "x" * 100 not in path.read_text()


def test_the_server_says_when_it_closes(capsys):
    import uvicorn

    from app.serve import _Main

    server = _Main(uvicorn.Config("app.main:app"))
    server.ports = [8000, 8443]
    server.say_closed()
    server.say_closed()  # once
    assert capsys.readouterr().out.count("ปิดระบบแล้ว ปล่อยพอร์ต 8000 และ 8443") == 1

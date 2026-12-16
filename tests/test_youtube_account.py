"""The optional YouTube account: off unless the host connects one; its cookies are
checked, kept private, used only for video-lane runs, and never sent back."""
from __future__ import annotations

import stat

import pytest
from fastapi.testclient import TestClient

from app import youtube_account, youtube_gate as gate
from app.auth import get_host_pin

SIGNED_IN = (
    "# Netscape HTTP Cookie File\n"
    ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tsecret-sid\n"
    ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tPREF\tf6=40000000\n"
)
SIGNED_OUT = (
    "# Netscape HTTP Cookie File\n"
    ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tPREF\tf6=40000000\n"
)


@pytest.fixture(autouse=True)
def _cookies_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(youtube_account, "COOKIES_PATH", tmp_path / "youtube_cookies.txt")
    monkeypatch.setattr(youtube_account, "_invalid_since", None)


def _host() -> TestClient:
    from app.main import app

    c = TestClient(app)
    assert c.post("/api/auth/login", json={"pin": get_host_pin()}).status_code == 200
    return c


def test_nothing_is_used_unless_the_host_connects_an_account():
    from app.youtube_service import _AccountRun

    assert not youtube_account.connected()
    with _AccountRun() as extra:
        assert extra == {}


def test_signed_in_cookies_are_kept_private_and_lent_per_run():
    from app.youtube_service import _AccountRun

    youtube_account.save(SIGNED_IN)
    mode = stat.S_IMODE(youtube_account.COOKIES_PATH.stat().st_mode)
    assert mode == 0o600
    with _AccountRun() as extra:
        copy = extra["cookiefile"]
        assert copy != str(youtube_account.COOKIES_PATH)
        # yt-dlp renews a cookie during the run: it is kept afterwards
        with open(copy, "a") as f:
            f.write(".youtube.com\tTRUE\t/\tTRUE\t2000000000\tVISITOR_INFO1_LIVE\tnew\n")
    assert "VISITOR_INFO1_LIVE" in youtube_account.COOKIES_PATH.read_text()
    assert not list(youtube_account._borrowed_dir().iterdir())


@pytest.mark.parametrize(
    "text, says",
    [(SIGNED_OUT, "ยังไม่ได้ล็อกอิน"),
     ("# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tTRUE\t2000000000\tSID\tx\n", "youtube.com"), ("hello\n", "cookies.txt"), ("x" * (1024 * 1024 + 1), "ใหญ่")],
)
def test_wrong_files_are_refused(text, says):
    with pytest.raises(youtube_account.CookiesError, match=says):
        youtube_account.save(text)
    assert not youtube_account.connected()


def test_the_endpoints_never_send_the_cookies_back():
    c = _host()
    assert c.get("/api/youtube/account").json() == {"connected": False}
    gate.note_blocked("Sign in to confirm you're not a bot")
    res = c.post("/api/youtube/account", content=SIGNED_IN, headers={"Content-Type": "text/plain"})
    assert res.status_code == 200 and res.json()["connected"] is True
    assert "secret-sid" not in res.text and "secret-sid" not in c.get("/api/youtube/account").text
    assert not gate.is_resting()  # connecting tries again at once
    assert c.delete("/api/youtube/account").json() == {"connected": False}
    assert not youtube_account.COOKIES_PATH.exists()


def test_guests_cannot_connect_an_account():
    from app.main import app

    res = TestClient(app).post("/api/youtube/account", content=SIGNED_IN)
    assert res.status_code == 401 and not youtube_account.connected()


def test_the_pop_up_says_which_refusal_and_retry_now_ends_the_rest():
    from app import main

    assert main._youtube_notice() is None
    gate.note_blocked("[youtube] x: Sign in to confirm you're not a bot")
    notice = main._youtube_notice()
    assert notice["kind"] == "signin" and notice["account"] is False and notice["until"] > 0
    assert _host().post("/api/youtube/retry-now").status_code == 200
    assert main._youtube_notice() is None
    gate.note_blocked("HTTP Error 429")  # the next block still rests longer than the last
    assert gate.notice()["kind"] == "busy" and gate.resting_for() > 200


def test_expired_cookies_are_noticed():
    from app import main

    youtube_account.save(SIGNED_IN)
    youtube_account.mark_invalid()
    assert main._youtube_notice()["expired"] is True

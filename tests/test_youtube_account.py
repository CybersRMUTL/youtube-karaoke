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


# --- Signing in from a browser on this machine ---------------------------------------


def _cookie(name: str, domain: str = ".youtube.com"):
    import http.cookiejar

    return http.cookiejar.Cookie(
        0, name, f"v-{name}", None, False, domain, True, True, "/", True, True,
        2000000000, False, None, None, {"HttpOnly": None},
    )


def test_the_sign_in_page_opens_in_a_profile_of_its_own(monkeypatch):
    calls = []
    monkeypatch.setattr(youtube_account, "_program", lambda b: "/fake/chrome" if b == "chrome" else None)
    monkeypatch.setattr(youtube_account._subprocess, "Popen", lambda cmd, **kw: calls.append(cmd))
    assert youtube_account.browsers() == [{"id": "chrome", "name": "Google Chrome"}]
    youtube_account.open_signin("chrome")
    assert calls[0][0] == "/fake/chrome"
    assert "--profile-directory=Karaoke" in calls[0] and youtube_account.SIGNIN_URL in calls[0]
    with pytest.raises(youtube_account.CookiesError):
        youtube_account.open_signin("brave")  # not on this machine


def test_the_login_is_read_from_that_profile_only(monkeypatch):
    import yt_dlp.cookies

    asked = []

    def fake_extract(browser, profile, **kw):
        asked.append((browser, profile))
        return [_cookie("SID"), _cookie("PREF"), _cookie("other", ".example.com")]

    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", fake_extract)
    youtube_account.import_from_browser("chrome")
    assert asked == [("chrome", "Karaoke")]
    text = youtube_account.COOKIES_PATH.read_text()
    assert "v-SID" in text and "#HttpOnly_.youtube.com" in text and "example.com" not in text
    from app.youtube_service import _AccountRun

    with _AccountRun() as extra:
        assert "cookiefile" in extra


def test_not_signed_in_yet_says_so(monkeypatch):
    import yt_dlp.cookies

    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", lambda *a, **k: [_cookie("PREF")])
    with pytest.raises(youtube_account.CookiesError, match="ยังไม่ได้ล็อกอิน"):
        youtube_account.import_from_browser("chrome")

    def no_profile(*a, **k):
        raise FileNotFoundError("no Karaoke profile")

    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", no_profile)
    with pytest.raises(youtube_account.CookiesError, match="เปิดหน้าล็อกอิน"):
        youtube_account.import_from_browser("chrome")
    assert not youtube_account.connected()


def test_the_browser_endpoints_need_the_host(monkeypatch):
    from app.main import app

    guest = TestClient(app)
    assert guest.post("/api/youtube/account/open-signin", json={"browser": "chrome"}).status_code == 401
    assert guest.post("/api/youtube/account/from-browser", json={"browser": "chrome"}).status_code == 401
    monkeypatch.setattr(youtube_account, "_program", lambda b: None)
    c = _host()
    assert c.get("/api/youtube/browsers").json()["browsers"] == []
    res = c.post("/api/youtube/account/open-signin", json={"browser": "chrome"})
    assert res.status_code == 400 and "ไม่พบ" in res.json()["detail"]


def test_a_missing_profile_is_reported_by_the_real_reader(tmp_path, monkeypatch):
    """yt-dlp itself (not a fake) runs up to looking for the profile's cookies."""
    import yt_dlp.cookies

    monkeypatch.setattr(
        yt_dlp.cookies, "_get_chromium_based_browser_settings",
        lambda b: {"browser_dir": str(tmp_path), "keyring_name": "Chrome", "supports_profiles": True},
    )
    with pytest.raises(youtube_account.CookiesError) as err:
        youtube_account.import_from_browser("chrome")
    assert isinstance(err.value.__cause__, FileNotFoundError)

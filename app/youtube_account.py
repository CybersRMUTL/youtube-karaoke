"""A YouTube account's cookies, for when YouTube says "Sign in to confirm you're not a
bot": requests made as a signed-in viewer are let through.

The host signs in themselves (in a private browser window, with a spare Google account:
an account used this way may be suspended), exports the cookies to a cookies.txt file
and gives it to Control. The password never passes through here.

The cookies are kept in .cache/youtube_cookies.txt, readable by this user only, never
sent back to a page, never backed up. Every yt-dlp run gets its own copy (two runs at
once must not write one file); YouTube renews some cookies as they are used, so a run's
copy is put back when it ends.
"""
from __future__ import annotations

import http.cookiejar
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

COOKIES_PATH = Path(__file__).resolve().parent.parent / ".cache" / "youtube_cookies.txt"
_BORROWED_DIR_NAME = "youtube_cookies.in_use"
_MAX_BYTES = 1024 * 1024
# Cookies a signed-in YouTube session has (any one of them is enough).
_SIGNED_IN = {"SID", "__Secure-1PSID", "__Secure-3PSID", "SAPISID", "__Secure-3PAPISID", "LOGIN_INFO"}

_lock = threading.Lock()
_invalid_since: float | None = None  # YouTube said these cookies no longer work


class CookiesError(ValueError):
    pass


def _borrowed_dir() -> Path:
    return COOKIES_PATH.parent / _BORROWED_DIR_NAME


def _write_private(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _youtube_cookie_names(path: Path) -> set[str]:
    jar = http.cookiejar.MozillaCookieJar(str(path))
    jar.load(ignore_discard=True, ignore_expires=True)
    return {c.name for c in jar if "youtube.com" in c.domain or "google.com" in c.domain}


def check(text: str) -> None:
    """Raise CookiesError unless text is a cookies.txt with a signed-in YouTube session."""
    if len(text.encode("utf-8")) > _MAX_BYTES:
        raise CookiesError("ไฟล์ใหญ่เกินไป (cookies.txt ปกติไม่ถึง 1 MB)")
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and len(line.split("\t")) != 7:
            raise CookiesError("อ่านไฟล์ไม่ได้: ต้องเป็นไฟล์ cookies.txt (Netscape format)")
        if line.startswith("#HttpOnly_") and len(line.split("\t")) != 7:
            raise CookiesError("อ่านไฟล์ไม่ได้: ต้องเป็นไฟล์ cookies.txt (Netscape format)")
    probe = COOKIES_PATH.parent / f".cookies-check-{secrets.token_hex(4)}.txt"
    try:
        body = text if text.lstrip().startswith("# ") else "# Netscape HTTP Cookie File\n" + text
        _write_private(probe, body)
        try:
            names = _youtube_cookie_names(probe)
        except (http.cookiejar.LoadError, OSError, ValueError) as exc:
            raise CookiesError("อ่านไฟล์ไม่ได้: ต้องเป็นไฟล์ cookies.txt (Netscape format)") from exc
    finally:
        probe.unlink(missing_ok=True)
    if not names:
        raise CookiesError("ในไฟล์ไม่มี cookies ของ youtube.com: ส่งออกจากแท็บ YouTube ที่ล็อกอินอยู่")
    if not names & _SIGNED_IN:
        raise CookiesError("ยังไม่ได้ล็อกอิน: ในไฟล์ไม่มี cookies ของบัญชีที่ล็อกอิน ล็อกอิน YouTube ก่อนแล้วส่งออกใหม่")


def save(text: str) -> None:
    global _invalid_since
    check(text)
    body = text if text.lstrip().startswith("# ") else "# Netscape HTTP Cookie File\n" + text
    with _lock:
        _write_private(COOKIES_PATH, body)
        _invalid_since = None
    print("[YouTube] เชื่อมบัญชี YouTube แล้ว (cookies)", flush=True)


def forget() -> None:
    global _invalid_since
    with _lock:
        COOKIES_PATH.unlink(missing_ok=True)
        _invalid_since = None
    print("[YouTube] ยกเลิกการเชื่อมบัญชี YouTube แล้ว", flush=True)


def connected() -> bool:
    return COOKIES_PATH.exists()


def mark_invalid() -> None:
    """YouTube said the account's cookies no longer work (signed out, or expired)."""
    global _invalid_since
    if connected() and _invalid_since is None:
        _invalid_since = time.time()
        print("[YouTube] cookies ของบัญชีที่เชื่อมไว้ใช้ไม่ได้แล้ว: เชื่อมบัญชีใหม่ใน Control", flush=True)


def status() -> dict[str, Any]:
    if not connected():
        return {"connected": False}
    try:
        saved_at = int(COOKIES_PATH.stat().st_mtime)
    except OSError:
        saved_at = None
    return {"connected": True, "saved_at": saved_at, "expired": _invalid_since is not None}


def borrow() -> Path | None:
    """A private copy of the cookies for one yt-dlp run (None: no account connected)."""
    with _lock:
        if not COOKIES_PATH.exists():
            return None
        copy = _borrowed_dir() / f"{secrets.token_hex(6)}.txt"
        try:
            _write_private(copy, COOKIES_PATH.read_text(encoding="utf-8"))
        except OSError as exc:
            print(f"[YouTube] could not use the account cookies: {exc}", flush=True)
            return None
        return copy


def give_back(copy: Path) -> None:
    """After the run: keep the cookies YouTube renewed in it (if the account is still
    connected and the copy still reads as a signed-in session), then delete the copy."""
    try:
        with _lock:
            if COOKIES_PATH.exists() and copy.exists():
                text = copy.read_text(encoding="utf-8")
                if text != COOKIES_PATH.read_text(encoding="utf-8"):
                    try:
                        if _youtube_cookie_names(copy) & _SIGNED_IN:
                            _write_private(COOKIES_PATH, text)
                    except (http.cookiejar.LoadError, OSError, ValueError):
                        pass
    except OSError:
        pass
    finally:
        copy.unlink(missing_ok=True)


def clean_leftovers() -> None:
    """Copies left by a run the server did not finish (it was stopped)."""
    d = _borrowed_dir()
    if d.is_dir():
        for p in d.iterdir():
            p.unlink(missing_ok=True)

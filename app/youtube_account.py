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


# --- Signing in from a browser on this machine -------------------------------------------
# Finding and exporting a cookies.txt is hard. Instead Control opens YouTube's sign-in page
# in a browser profile of its own (named "Karaoke": the host's everyday profile and main
# account are never touched), and once the host has signed in there, the cookies are read
# from that profile (yt-dlp's cookies-from-browser) and kept as above.

import os as _os
import shutil as _shutil
import subprocess as _subprocess
import sys as _sys

PROFILE = "Karaoke"
SIGNIN_URL = "https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F"

# yt-dlp's name -> (shown name, where its program is on macOS / Windows / Linux)
_BROWSERS: dict[str, tuple[str, list[str]]] = {
    "chrome": ("Google Chrome", [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
        "google-chrome", "google-chrome-stable",
    ]),
    "brave": ("Brave", [
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LocalAppData%\BraveSoftware\Brave-Browser\Application\brave.exe",
        "brave-browser",
    ]),
    "edge": ("Microsoft Edge", [
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
        "microsoft-edge",
    ]),
    "chromium": ("Chromium", [
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "chromium", "chromium-browser",
    ]),
}


def _program(browser: str) -> str | None:
    for where in _BROWSERS[browser][1]:
        if _os.sep in where or "\\" in where or where.startswith("/"):
            path = _os.path.expandvars(where)
            if "%" not in path and _os.path.isfile(path):
                return path
        elif found := _shutil.which(where):
            return found
    return None


def browsers() -> list[dict[str, str]]:
    """Browsers on this machine that can sign in with a profile of their own."""
    return [{"id": b, "name": name} for b, (name, _) in _BROWSERS.items() if _program(b)]


def open_signin(browser: str) -> None:
    """Open YouTube's sign-in page in the browser's "Karaoke" profile (made the first
    time), on this machine's screen."""
    if browser not in _BROWSERS or not (program := _program(browser)):
        raise CookiesError("ไม่พบเบราว์เซอร์นี้ในเครื่องที่รันระบบ")
    cmd = [program, f"--profile-directory={PROFILE}", "--no-first-run", "--no-default-browser-check", SIGNIN_URL]
    kwargs: dict[str, Any] = {"stdin": _subprocess.DEVNULL, "stdout": _subprocess.DEVNULL, "stderr": _subprocess.DEVNULL}
    if _sys.platform != "win32":
        kwargs["start_new_session"] = True  # not ended by the server's Ctrl+C
    _subprocess.Popen(cmd, **kwargs)
    print(f"[YouTube] เปิดหน้าล็อกอิน YouTube ใน {_BROWSERS[browser][0]} โปรไฟล์ {PROFILE}", flush=True)


class _Quiet:
    def debug(self, msg: str, *a: Any, **k: Any) -> None: pass
    def info(self, msg: str, *a: Any, **k: Any) -> None: pass
    def warning(self, msg: str, *a: Any, **k: Any) -> None: pass
    def error(self, msg: str, *a: Any, **k: Any) -> None: pass

    class _Bar:
        def print(self, *a: Any) -> None: pass
        def close(self) -> None: pass
        def __enter__(self) -> "_Quiet._Bar": return self
        def __exit__(self, *a: Any) -> None: pass

    def progress_bar(self) -> "_Quiet._Bar":
        return self._Bar()


def import_from_browser(browser: str) -> None:
    """Read the signed-in YouTube session from the browser's "Karaoke" profile and keep
    it (only youtube.com and google.com cookies). On macOS the system may ask once to
    let this read the browser's saved keys."""
    if browser not in _BROWSERS:
        raise CookiesError("ไม่รู้จักเบราว์เซอร์นี้")
    from yt_dlp.cookies import extract_cookies_from_browser

    try:
        jar = extract_cookies_from_browser(browser, PROFILE, logger=_Quiet())
    except Exception as exc:  # no such profile yet, the key was refused, ...
        raise CookiesError(
            f"อ่านการล็อกอินจาก {_BROWSERS[browser][0]} ไม่ได้: กด \"เปิดหน้าล็อกอิน\" แล้วล็อกอินก่อน"
            " (ถ้า Mac ถามรหัสผ่านเพื่อให้อ่าน \"Safe Storage\" ให้กดอนุญาต)"
        ) from exc
    keep = [c for c in jar if c.domain.endswith(("youtube.com", "google.com"))]
    if not keep:
        raise CookiesError("ยังไม่ได้ล็อกอิน YouTube ในหน้าต่างนั้น: ล็อกอินให้เสร็จก่อน แล้วกดอีกครั้ง")
    lines = ["# Netscape HTTP Cookie File"]
    for c in keep:
        name = c.name
        lines.append("\t".join([
            ("#HttpOnly_" if c.has_nonstandard_attr("HttpOnly") else "") + c.domain,
            "TRUE" if c.domain.startswith(".") else "FALSE",
            c.path or "/",
            "TRUE" if c.secure else "FALSE",
            str(int(c.expires or 0)),
            name,
            c.value or "",
        ]))
    save("\n".join(lines) + "\n")

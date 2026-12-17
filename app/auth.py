"""Host authentication, signed session cookies, and login rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict
from pathlib import Path

from fastapi import HTTPException, Request

SESSION_COOKIE_NAME = "karaoke_host_session"
SESSION_TTL_SEC = 12 * 3600  # 12 hours

# "Remember the passcode on this device": a long-lived cookie that is only good while the
# PIN stays the same (it is signed over the PIN), so a new PIN makes every one of them void.
REMEMBER_COOKIE_NAME = "karaoke_host_remember"
REMEMBER_TTL_SEC = 365 * 24 * 3600
REMEMBER_KEY_PATH = Path(__file__).resolve().parent.parent / ".cache" / "host_remember.key"

_MAX_FAILED_ATTEMPTS = 5
_LOCKOUT_WINDOW_SEC = 60

# The PIN and the key that signs logins are made once and kept on this machine, so a
# restart (by hand, after a crash, after an update) changes neither: nobody has to log in
# again. The PIN changes only when the host asks for a new one (change_pin) or the file is
# deleted; KARAOKE_ADMIN_PIN, when set, is used instead and never changes.
PIN_PATH = Path(__file__).resolve().parent.parent / ".cache" / "host_pin"
SESSION_KEY_PATH = Path(__file__).resolve().parent.parent / ".cache" / "host_session.key"

_HOST_PIN: str | None = None
_SECRET_KEY: bytes | None = None


def _new_pin(old: str = "") -> str:
    while True:
        pin = str(secrets.randbelow(900000) + 100000)
        if pin != old:
            return pin


def _write_private(path: Path, data: bytes) -> bool:
    """Write a file only this user can read (atomically). False if it could not be."""
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        return True
    except OSError as exc:
        print(f"[Auth] could not keep {path.name}: {exc}", flush=True)
        return False


def _kept_pin(path: Path | None = None) -> str:
    path = path or PIN_PATH
    try:
        pin = path.read_text(encoding="utf-8").strip()
        if pin.isdigit() and 4 <= len(pin) <= 12:
            return pin
    except OSError:
        pass
    pin = _new_pin()
    _write_private(path, pin.encode("utf-8"))  # unwritable: new on every start, as before
    return pin


def _pin() -> str:
    global _HOST_PIN
    if _HOST_PIN is None:
        _HOST_PIN = os.environ.get("KARAOKE_ADMIN_PIN") or _kept_pin()
    return _HOST_PIN


def _session_key() -> bytes:
    global _SECRET_KEY
    if _SECRET_KEY is None:
        _SECRET_KEY = _key_file(SESSION_KEY_PATH)
    return _SECRET_KEY


def change_pin() -> str:
    """A new random PIN (kept for later starts), and every device logged out: logins are
    re-signed with a new key, and remembered devices are signed over the old PIN."""
    global _HOST_PIN, _SECRET_KEY
    if is_pin_fixed():
        raise ValueError("PIN มาจาก KARAOKE_ADMIN_PIN ให้เปลี่ยนที่ค่านั้นแล้วเปิดระบบใหม่")
    pin = _new_pin(_pin())
    _write_private(PIN_PATH, pin.encode("utf-8"))
    key = secrets.token_bytes(32)
    _write_private(SESSION_KEY_PATH, key)
    _HOST_PIN, _SECRET_KEY = pin, key
    _failed_attempts.clear()
    print(f"[Auth] เปลี่ยน PIN แล้ว: {pin}", flush=True)
    return pin


_failed_attempts: dict[str, list[float]] = defaultdict(list)


def get_host_pin() -> str:
    """Return the active Host PIN (KARAOKE_ADMIN_PIN, or the one kept on this machine)."""
    return _pin()


def verify_pin(candidate: str, client_ip: str = "unknown") -> bool:
    """Verify the Host PIN with rate limiting and constant-time comparison."""
    now = time.monotonic()
    recent = [t for t in _failed_attempts[client_ip] if now - t < _LOCKOUT_WINDOW_SEC]
    _failed_attempts[client_ip] = recent

    if len(recent) >= _MAX_FAILED_ATTEMPTS:
        raise HTTPException(
            status_code=429,
            detail="ลองรหัสผิดหลายครั้งเกินไป กรุณารอ 1 นาทีแล้วลองใหม่",
        )

    if hmac.compare_digest(candidate.strip(), _pin()):
        _failed_attempts.pop(client_ip, None)
        return True

    _failed_attempts[client_ip].append(now)
    return False


def create_session_token() -> str:
    """Create an HMAC-SHA256 signed session token with expiration timestamp."""
    exp = int(time.time()) + SESSION_TTL_SEC
    nonce = secrets.token_hex(12)
    payload = f"{exp}.{nonce}"
    sig = hmac.new(_session_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: str | None) -> bool:
    """Verify signature and expiry of a session cookie token."""
    if not token:
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    exp_str, nonce, sig = parts
    payload = f"{exp_str}.{nonce}"
    expected_sig = hmac.new(_session_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return False
    try:
        return int(exp_str) > int(time.time())
    except ValueError:
        return False


def is_pin_fixed() -> bool:
    """True when the PIN comes from KARAOKE_ADMIN_PIN (then only that setting changes it)."""
    return bool(os.environ.get("KARAOKE_ADMIN_PIN"))


def _key_file(path: Path) -> bytes:
    """A secret kept on this machine (made once). Unwritable: it lasts until the server stops."""
    try:
        key = path.read_bytes()
        if len(key) >= 32:
            return key
    except OSError:
        pass
    key = secrets.token_bytes(32)
    _write_private(path, key)
    return key


def _remember_key(path: Path | None = None) -> bytes:
    """A secret kept on this machine for signing remembered devices (made once)."""
    return _key_file(path or REMEMBER_KEY_PATH)


def _remember_sig(issued: str, pin: str, key: bytes) -> str:
    msg = f"remember.{issued}.{pin}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def create_remember_token(key_path: Path | None = None) -> str:
    """A token that keeps this device signed in until the PIN changes (or a year passes)."""
    issued = str(int(time.time()))
    return f"{issued}.{_remember_sig(issued, _pin(), _remember_key(key_path))}"


def verify_remember_token(token: str | None, key_path: Path | None = None) -> bool:
    """True while the PIN is the one the token was made with and it has not expired."""
    if not token:
        return False
    issued, _, sig = token.partition(".")
    if not issued.isdigit() or not sig:
        return False
    if int(issued) + REMEMBER_TTL_SEC < time.time():
        return False
    expected = _remember_sig(issued, _pin(), _remember_key(key_path))
    return hmac.compare_digest(sig, expected)


def is_remembered(request: Request) -> bool:
    return verify_remember_token(request.cookies.get(REMEMBER_COOKIE_NAME))


def has_stale_remember(request: Request) -> bool:
    """A remembered-device cookie that no longer works (the PIN changed): to be removed."""
    token = request.cookies.get(REMEMBER_COOKIE_NAME)
    return bool(token) and not verify_remember_token(token)


def guest_port() -> int:
    """The extra port opened for guests only (app/serve.py --guest-port), 0 when none."""
    try:
        return int(os.environ.get("KARAOKE_GUEST_PORT_OPEN") or 0)
    except ValueError:
        return 0


def on_guest_port(request: Request) -> bool:
    """Did this request come in on the guests' own port? Nothing there is the host's."""
    port = guest_port()
    server = request.scope.get("server") or ()
    return bool(port) and len(server) > 1 and server[1] == port


def is_host_authenticated(request: Request) -> bool:
    """Return True if the request carries a valid Host session cookie, or comes from a
    device that remembered the passcode while it is still the same. Never on the guest
    port: it serves the request page only."""
    if on_guest_port(request):
        return False
    return verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)) or is_remembered(request)


def require_host(request: Request) -> None:
    """FastAPI dependency that enforces Host authentication."""
    if not is_host_authenticated(request):
        raise HTTPException(status_code=401, detail="ต้องเข้าสู่ระบบผู้ควบคุม (Host) ก่อน")

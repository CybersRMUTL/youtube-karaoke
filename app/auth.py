"""Host authentication, signed session cookies, and login rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import json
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

# A restart from Control (after an update) hands the PIN and the session key to the new
# process, so the host stays logged in and remembered devices keep working. Kept in a
# file only this user can read, taken (and deleted) at startup, and good for 2 minutes:
# a karaoke started by hand later still gets a new PIN, as before.
RESTART_HANDOFF_PATH = Path(__file__).resolve().parent.parent / ".cache" / "restart_handoff.json"
_HANDOFF_MAX_AGE_S = 120


def _take_restart_handoff(path: Path | None = None) -> dict[str, str]:
    path = path or RESTART_HANDOFF_PATH
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    if not isinstance(data, dict) or not 0 <= time.time() - float(data.get("at") or 0) <= _HANDOFF_MAX_AGE_S:
        return {}
    pin, secret = str(data.get("pin") or ""), str(data.get("secret") or "")
    try:
        if pin.isdigit() and len(bytes.fromhex(secret)) == 32:
            return {"pin": pin, "secret": secret}
    except ValueError:
        pass
    return {}


def write_restart_handoff(path: Path | None = None) -> None:
    """Called just before this server restarts itself (app/serve.py)."""
    path = path or RESTART_HANDOFF_PATH
    data = json.dumps({"at": time.time(), "pin": _HOST_PIN, "secret": _SECRET_KEY.hex()})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(data)
    except OSError as exc:
        print(f"[Auth] could not keep the PIN across the restart: {exc}", flush=True)


_handoff = _take_restart_handoff()
_SECRET_KEY: bytes = bytes.fromhex(_handoff["secret"]) if _handoff else secrets.token_bytes(32)
_HOST_PIN: str = (
    os.environ.get("KARAOKE_ADMIN_PIN") or _handoff.get("pin") or str(secrets.randbelow(900000) + 100000)
)
_failed_attempts: dict[str, list[float]] = defaultdict(list)


def get_host_pin() -> str:
    """Return the active Host PIN (from KARAOKE_ADMIN_PIN or generated on startup)."""
    return _HOST_PIN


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

    if hmac.compare_digest(candidate.strip(), _HOST_PIN):
        _failed_attempts.pop(client_ip, None)
        return True

    _failed_attempts[client_ip].append(now)
    return False


def create_session_token() -> str:
    """Create an HMAC-SHA256 signed session token with expiration timestamp."""
    exp = int(time.time()) + SESSION_TTL_SEC
    nonce = secrets.token_hex(12)
    payload = f"{exp}.{nonce}"
    sig = hmac.new(_SECRET_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()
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
    expected_sig = hmac.new(_SECRET_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return False
    try:
        return int(exp_str) > int(time.time())
    except ValueError:
        return False


def is_pin_fixed() -> bool:
    """True when the PIN comes from KARAOKE_ADMIN_PIN, so it stays the same after a restart;
    a generated PIN is new on every start (and so is every remembered device forgotten)."""
    return bool(os.environ.get("KARAOKE_ADMIN_PIN"))


def _remember_key(path: Path | None = None) -> bytes:
    """A secret kept on this machine for signing remembered devices (made once)."""
    path = path or REMEMBER_KEY_PATH
    try:
        key = path.read_bytes()
        if len(key) >= 32:
            return key
    except OSError:
        pass
    key = secrets.token_bytes(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(key)
        os.chmod(path, 0o600)
    except OSError:
        pass  # unwritable: the key lasts until the server stops
    return key


def _remember_sig(issued: str, pin: str, key: bytes) -> str:
    msg = f"remember.{issued}.{pin}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def create_remember_token(key_path: Path | None = None) -> str:
    """A token that keeps this device signed in until the PIN changes (or a year passes)."""
    issued = str(int(time.time()))
    return f"{issued}.{_remember_sig(issued, _HOST_PIN, _remember_key(key_path))}"


def verify_remember_token(token: str | None, key_path: Path | None = None) -> bool:
    """True while the PIN is the one the token was made with and it has not expired."""
    if not token:
        return False
    issued, _, sig = token.partition(".")
    if not issued.isdigit() or not sig:
        return False
    if int(issued) + REMEMBER_TTL_SEC < time.time():
        return False
    expected = _remember_sig(issued, _HOST_PIN, _remember_key(key_path))
    return hmac.compare_digest(sig, expected)


def is_remembered(request: Request) -> bool:
    return verify_remember_token(request.cookies.get(REMEMBER_COOKIE_NAME))


def has_stale_remember(request: Request) -> bool:
    """A remembered-device cookie that no longer works (the PIN changed): to be removed."""
    token = request.cookies.get(REMEMBER_COOKIE_NAME)
    return bool(token) and not verify_remember_token(token)


def is_host_authenticated(request: Request) -> bool:
    """Return True if the request carries a valid Host session cookie, or comes from a
    device that remembered the passcode while it is still the same."""
    return verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)) or is_remembered(request)


def require_host(request: Request) -> None:
    """FastAPI dependency that enforces Host authentication."""
    if not is_host_authenticated(request):
        raise HTTPException(status_code=401, detail="ต้องเข้าสู่ระบบผู้ควบคุม (Host) ก่อน")

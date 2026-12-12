"""Host authentication, signed session cookies, and login rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict

from fastapi import HTTPException, Request

SESSION_COOKIE_NAME = "karaoke_host_session"
SESSION_TTL_SEC = 12 * 3600  # 12 hours

_MAX_FAILED_ATTEMPTS = 5
_LOCKOUT_WINDOW_SEC = 60

_SECRET_KEY: bytes = secrets.token_bytes(32)
_HOST_PIN: str = os.environ.get("KARAOKE_ADMIN_PIN") or str(secrets.randbelow(900000) + 100000)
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


def is_host_authenticated(request: Request) -> bool:
    """Return True if the request carries a valid Host session cookie."""
    return verify_session_token(request.cookies.get(SESSION_COOKIE_NAME))


def require_host(request: Request) -> None:
    """FastAPI dependency that enforces Host authentication."""
    if not is_host_authenticated(request):
        raise HTTPException(status_code=401, detail="ต้องเข้าสู่ระบบผู้ควบคุม (Host) ก่อน")

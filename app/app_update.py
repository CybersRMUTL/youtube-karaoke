"""Is there a newer version of this program on GitHub, and what changed?
Control > settings > ระบบ shows it, lists the changes, and updates with one click: git pull,
the libraries again if requirements changed, then the server restarts itself (app/serve.py)
in the same terminal. The install script does the same steps (install.sh, install.ps1).

Only a plain fast-forward is done: a checkout with its own edits or commits is never
touched, and says so instead."""

from __future__ import annotations

import asyncio
import secrets
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from typing import Any, Callable

REPO = Path(__file__).resolve().parent.parent
_CHECK_EVERY_S = 6 * 3600
_MAX_CHANGES = 30  # commits listed; the rest is a count
_REQUIREMENT_FILES = ("requirements.txt", "requirements-nvidia.txt")

_update_lock = asyncio.Lock()
_last_fetch = 0.0
_fetch_error: str | None = None
_restarter: Callable[[], None] | None = None
# Different every time the server starts: a page that asked for a restart reloads once
# this changes (a quick restart can come back before the page ever sees it gone).
BOOT_ID = secrets.token_hex(6)


def _git(*args: str, timeout: float = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
    )


def _out(*args: str) -> str | None:
    try:
        proc = _git(*args)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _head() -> str | None:
    return _out("rev-parse", "HEAD")


# The commit this server process started from: after a pull, the code on disk is newer
# than what runs until a restart.
_started_head = _head()


def set_restarter(fn: Callable[[], None] | None) -> None:
    """app/serve.py registers how this server restarts itself (None: it can't, e.g. when
    run by uvicorn directly; then the host restarts it with the karaoke command)."""
    global _restarter
    _restarter = fn


def can_restart() -> bool:
    return _restarter is not None


def _fetch() -> None:
    """Ask GitHub for new commits, at most every 6 hours unless forced by the caller."""
    global _last_fetch, _fetch_error
    try:
        proc = _git("fetch", "--quiet", "--no-tags", timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        _fetch_error = str(exc)
        return
    if proc.returncode == 0:
        _last_fetch = time.time()
        _fetch_error = None
    else:
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        _fetch_error = lines[-1] if lines else "?"
        print(f"[Update] could not check GitHub for a new version: {_fetch_error}", flush=True)


def _changes(upstream: str) -> list[dict[str, str]]:
    raw = _out("log", f"--max-count={_MAX_CHANGES}", "--format=%h%x1f%s%x1f%cI%x1e", f"HEAD..{upstream}") or ""
    changes = []
    for entry in raw.split("\x1e"):
        parts = entry.strip().split("\x1f")
        if len(parts) == 3:
            changes.append({"commit": parts[0], "title": parts[1], "date": parts[2]})
    return changes


def _status_sync(fetch: bool) -> dict[str, Any]:
    if _head() is None:
        return {"available": False, "reason": "not_git"}
    upstream = _out("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if not upstream:
        return {"available": False, "reason": "no_upstream"}
    if fetch:
        _fetch()
    behind = int(_out("rev-list", "--count", f"HEAD..{upstream}") or 0)
    ahead = int(_out("rev-list", "--count", f"{upstream}..HEAD") or 0)
    porcelain = _git("status", "--porcelain", "--untracked-files=no")  # "XY path": not stripped
    edited = [ln[3:] for ln in porcelain.stdout.splitlines() if ln.strip()] if porcelain.returncode == 0 else []
    head = _head()
    return {
        "available": True,
        "branch": upstream,
        "current": (head or "")[:7],
        "behind": behind,
        "ahead": ahead,  # commits made on this machine: never updated over
        "edited": edited[:10],  # files changed on this machine: never updated over
        "changes": _changes(upstream) if behind else [],
        "more": max(0, behind - _MAX_CHANGES),
        "checked_at": int(_last_fetch) or None,
        "check_error": _fetch_error,
        # Pulled (by the button or by hand) but this process still runs the old code.
        "restart_needed": bool(_started_head and head and head != _started_head),
        "can_restart": can_restart(),
        "updating": _update_lock.locked(),
    }


async def status(force: bool = False) -> dict[str, Any]:
    fetch = force or time.time() - _last_fetch >= _CHECK_EVERY_S
    try:
        return await asyncio.to_thread(_status_sync, fetch)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"[Update] status failed: {exc}", flush=True)
        return {"available": False, "reason": "error"}


def _requirements_file() -> str:
    """The library set this .venv was installed from (the GPU and CPU sets differ)."""
    try:
        metadata.version("onnxruntime-gpu")
        return "requirements-nvidia.txt"
    except metadata.PackageNotFoundError:
        return "requirements.txt"


def _update_sync() -> dict[str, Any]:
    before = _head()
    st = _status_sync(fetch=True)
    if not st.get("available"):
        return {"ok": False, "message": "โฟลเดอร์นี้ไม่ได้ติดตั้งจาก GitHub ด้วย git จึงอัปเดตจากหน้านี้ไม่ได้"}
    if st["edited"] or st["ahead"]:
        return {
            "ok": False,
            "message": "เครื่องนี้มีไฟล์หรือ commit ที่แก้เอง ระบบจึงไม่อัปเดตทับให้ ใช้คำสั่ง git บนเครื่องนี้แทน",
        }
    if not st["behind"]:
        return {"ok": True, "message": "เป็นรุ่นล่าสุดแล้ว", "pulled": False}
    proc = _git("pull", "--ff-only", "--quiet", timeout=180)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-2:]
        print(f"[Update] git pull failed: {' | '.join(tail)}", flush=True)
        return {"ok": False, "message": "ดึงรุ่นใหม่จาก GitHub ไม่สำเร็จ: " + " ".join(tail)}
    after = _head()
    print(f"[Update] updated {str(before)[:7]} -> {str(after)[:7]}", flush=True)

    changed = _out("diff", "--name-only", f"{before}..{after}") or ""
    if any(name in changed.splitlines() for name in _REQUIREMENT_FILES):
        reqs = _requirements_file()
        pip = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(REPO / reqs)],
            capture_output=True,
            text=True,
            timeout=1800,
        )
        if pip.returncode != 0:
            tail = (pip.stderr or pip.stdout).strip().splitlines()[-3:]
            print(f"[Update] installing libraries failed: {' | '.join(tail)}", flush=True)
            return {
                "ok": False,
                "pulled": True,
                "message": "ดึงรุ่นใหม่แล้ว แต่ติดตั้งไลบรารีไม่สำเร็จ ให้รันคำสั่งติดตั้งในหน้า README อีกครั้ง",
            }
        print(f"[Update] libraries installed from {reqs}", flush=True)
    return {"ok": True, "pulled": True, "message": "อัปเดตแล้ว"}


async def update() -> dict[str, Any]:
    """Pull the newest version (and its libraries); restarts are asked for separately."""
    if _update_lock.locked():
        return {"ok": False, "message": "กำลังอัปเดตอยู่", **(await status())}
    async with _update_lock:
        try:
            result = await asyncio.to_thread(_update_sync)
        except (OSError, subprocess.SubprocessError) as exc:
            result = {"ok": False, "message": f"อัปเดตไม่สำเร็จ: {exc}"}
    return {**(await status()), **result}


def restart_soon(delay_s: float = 1.0) -> bool:
    """Restart this server shortly (after the reply has gone out). False if it can't."""
    if _restarter is None:
        return False
    asyncio.get_running_loop().call_later(delay_s, _restarter)
    return True

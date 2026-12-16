"""Is the installed yt-dlp the newest? YouTube changes often and yt-dlp follows within
days; an old one gets "confirm you're not a bot" and missing formats more often.
Control > settings shows this and lets the host update it (a restart then loads it)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from importlib import metadata
from typing import Any

import httpx

_PYPI_URL = "https://pypi.org/pypi/yt-dlp/json"
_CHECK_EVERY_S = 6 * 3600
_latest: tuple[float, str | None] = (0.0, None)
_update_lock = asyncio.Lock()
_loaded_version: str | None = None  # the version this server process is running


def installed_version() -> str:
    """Version on disk (after an update, newer than the one loaded until a restart)."""
    try:
        return metadata.version("yt-dlp")
    except metadata.PackageNotFoundError:
        return "?"


def loaded_version() -> str:
    global _loaded_version
    if _loaded_version is None:
        try:
            import yt_dlp.version

            _loaded_version = str(yt_dlp.version.__version__)
        except Exception:
            _loaded_version = installed_version()
    return _loaded_version


def _as_tuple(version: str | None) -> tuple[int, ...]:
    parts = []
    for p in (version or "").split("."):
        try:
            parts.append(int(p))
        except ValueError:
            break
    return tuple(parts)


async def latest_version(force: bool = False) -> str | None:
    """Newest yt-dlp on PyPI, asked at most every 6 hours."""
    global _latest
    checked, version = _latest
    if not force and version and time.time() - checked < _CHECK_EVERY_S:
        return version
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(_PYPI_URL)
            resp.raise_for_status()
            version = str(resp.json()["info"]["version"])
    except Exception as exc:
        print(f"[yt-dlp] could not check for a newer version: {exc}", flush=True)
        return version  # the last known one, if any
    _latest = (time.time(), version)
    return version


async def status(force: bool = False) -> dict[str, Any]:
    latest = await latest_version(force)
    installed = installed_version()
    running = loaded_version()
    return {
        "installed": installed,
        "running": running,
        "latest": latest,
        "outdated": bool(latest) and _as_tuple(installed) < _as_tuple(latest),
        # Updated on disk but this process still runs the old one.
        "restart_needed": _as_tuple(installed) > _as_tuple(running),
        "updating": _update_lock.locked(),
    }


async def update() -> dict[str, Any]:
    """pip install --upgrade yt-dlp into this server's Python."""
    async with _update_lock:
        proc = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", "yt-dlp[default]"],
            capture_output=True,
            text=True,
            timeout=300,
        )
    ok = proc.returncode == 0
    tail = (proc.stdout if ok else proc.stderr or proc.stdout).strip().splitlines()[-3:]
    print(f"[yt-dlp] update {'done' if ok else 'failed'}: {' | '.join(tail)}", flush=True)
    return {"ok": ok, "message": "\n".join(tail), **(await status())}

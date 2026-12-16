"""Every request this server makes to YouTube goes through here: one at a time, a few
seconds apart, and all of them stop together while YouTube is blocking this address.

What YouTube's bot check looks at is the pattern from one address: bursts, several
requests at once, and carrying on right after being told to stop. So:

- Requests start one after another, with a short random gap that depends on the kind
  (searching is quick, subtitle files are slow: YouTube rate-limits those hardest). A
  gap is short on purpose: a search must not wait behind a long pause; background
  downloads keep their own, longer gaps on top (youtube_service._background_download).
- When YouTube blocks us ("Sign in to confirm you're not a bot", HTTP 429, "content isn't
  available, try again later"), requests rest, longer each time it happens again: 2, 5,
  15, 30, 60 minutes (give or take 30%). A request that works afterwards brings the next
  rest back down. There are two lanes: YouTube often refuses video pages, details and
  subtitle files while its search still answers, so a block there rests the "video"
  lane (details, downloads, subtitles) and searching goes on; a blocked search rests
  both.
- The rest, when the last request went out and the downloads of the last hour are kept
  in .cache/youtube_gate.json, so a restart does not forget them and start a burst.

A song Stage needs right now ("urgent") still keeps the gap but does not wait out a rest:
someone is standing at the microphone.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any

GATE_PATH = Path(__file__).resolve().parent.parent / ".cache" / "youtube_gate.json"

# Gap before a request of this kind, after the previous YouTube request started (seconds).
_GAPS: dict[str, tuple[float, float]] = {
    "search": (1.5, 3.0),
    "link": (1.0, 2.0),
    "info": (3.0, 6.0),
    "download": (2.0, 4.0),  # background downloads also keep their own 4-9 s gap
    "subtitles": (5.0, 10.0),
}
_REST_STEPS_S = (120, 300, 900, 1800, 3600)
_JITTER = 0.3

_BLOCK_PATTERNS = re.compile(
    r"confirm you.?re not a bot|sign in to confirm|too many requests|http error 429|http 429"
    r"|content isn.?t available, try again later",
    re.I,
)


class YouTubeResting(RuntimeError):
    """YouTube blocked this address a moment ago: no requests until the rest is over."""

    def __init__(self, seconds: float) -> None:
        self.seconds = max(1, int(seconds))
        mins = max(1, round(self.seconds / 60))
        super().__init__(f"YouTube ขอให้พักชั่วคราว อีกราว {mins} นาที")


def looks_blocked(text: str) -> bool:
    """Whether an error or warning from yt-dlp/YouTube means this address is being blocked."""
    return bool(_BLOCK_PATTERNS.search(text or ""))


def _jittered(seconds: float) -> float:
    return seconds * random.uniform(1 - _JITTER, 1 + _JITTER)


_SEARCH_KINDS = {"search", "link"}


def lane_of(kind: str) -> str:
    return "search" if kind in _SEARCH_KINDS else "video"


def _keys(lane: str) -> tuple[str, str]:
    """State keys of a lane's rest (the video lane keeps the original names)."""
    return ("rest_until", "rest_level") if lane == "video" else ("search_rest_until", "search_rest_level")


# --- State (wall-clock times, so it means the same after a restart) ------------------

_state_lock = threading.Lock()  # yt-dlp runs in threads: they report blocks from there
_state: dict[str, Any] | None = None


def _load() -> dict[str, Any]:
    global _state
    if _state is None:
        data: dict[str, Any] = {}
        try:
            raw = json.loads(GATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except (OSError, ValueError):
            pass

        def num(key: str) -> float:
            try:
                return float(data.get(key) or 0.0)
            except (TypeError, ValueError):
                return 0.0

        now = time.time()
        downloads = [float(t) for t in data.get("downloads") or [] if isinstance(t, (int, float))]
        _state = {
            "rest_until": num("rest_until"),
            "rest_level": int(num("rest_level")),
            "search_rest_until": num("search_rest_until"),
            "search_rest_level": int(num("search_rest_level")),
            "last_at": min(num("last_at"), now),
            "downloads": [t for t in downloads if 0 <= now - t < 3600],
            "reason": str(data.get("reason") or ""),
        }
    return _state


def _save() -> None:
    st = _load()
    tmp = GATE_PATH.with_suffix(".tmp")
    try:
        GATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(st), encoding="utf-8")
        os.replace(tmp, GATE_PATH)
    except OSError as exc:
        print(f"[YouTube] could not keep the request pacing: {exc}", flush=True)


def resting_for(lane: str = "video") -> float:
    """Seconds left of the lane's current rest (0: not resting)."""
    with _state_lock:
        return max(0.0, _load()[_keys(lane)[0]] - time.time())


def is_resting(lane: str = "video") -> bool:
    return resting_for(lane) > 0


def status() -> dict[str, Any]:
    with _state_lock:
        st = _load()
        now = time.time()
        return {
            "resting_s": max(0, int(st["rest_until"] - now)),
            "search_resting_s": max(0, int(st["search_rest_until"] - now)),
            "reason": st["reason"] if st["rest_until"] > now else "",
            "downloads_last_hour": sum(1 for t in st["downloads"] if now - t < 3600),
        }


def notice() -> dict[str, Any] | None:
    """What Control's pop-up says while YouTube has us resting, or None. Wall times, so
    it only changes when a rest starts or ends (not every second)."""
    with _state_lock:
        st = _load()
        now = time.time()
        if st["rest_until"] <= now:
            return None
        reason = st["reason"].lower()
        signin = "sign in" in reason or "not a bot" in reason
        return {
            "until": int(st["rest_until"]),
            "kind": "signin" if signin else "busy",
            "search_too": st["search_rest_until"] > now,
        }


def end_rest() -> None:
    """The host asked to try again now (or connected an account): the rests end; the
    next block still rests longer than the last one did."""
    with _state_lock:
        st = _load()
        st["rest_until"] = 0.0
        st["search_rest_until"] = 0.0
        _save()
    print("[YouTube] ลองใหม่ตอนนี้ (ผู้ควบคุมสั่ง): หยุดพัก", flush=True)


def _rest(st: dict[str, Any], lane: str, now: float) -> float | None:
    """Start the lane's next rest; None if it is resting already (the same block reported
    twice, e.g. by a download and its subtitle check, does not stack)."""
    until_key, level_key = _keys(lane)
    if st[until_key] > now:
        return None
    level = min(st[level_key], len(_REST_STEPS_S) - 1)
    rest = _jittered(_REST_STEPS_S[level])
    st[until_key] = now + rest
    st[level_key] = level + 1
    return rest


def note_blocked(reason: str, lane: str = "video") -> float:
    """YouTube refused us: the lane rests, longer than last time (a refused search rests
    both lanes). Returns the rest in seconds."""
    with _state_lock:
        st = _load()
        now = time.time()
        rest = _rest(st, lane, now)
        if lane == "search":
            _rest(st, "video", now)
        if rest is None:
            return st[_keys(lane)[0]] - now
        st["reason"] = reason[:200]
        _save()
    what = "every request" if lane == "search" else "video pages, downloads and subtitles (search goes on)"
    print(
        f"[YouTube] YouTube is blocking this address ({reason[:120]}): {what} rest {rest / 60:.0f} min",
        flush=True,
    )
    return rest


def note_ok(lane: str = "video") -> None:
    """A request worked: the lane's next block (if any) starts again from a shorter rest."""
    until_key, level_key = _keys(lane)
    with _state_lock:
        st = _load()
        if st[level_key] and st[until_key] <= time.time():
            st[level_key] = max(0, st[level_key] - 1)
            _save()


def downloads_last_hour() -> int:
    with _state_lock:
        now = time.time()
        return sum(1 for t in _load()["downloads"] if now - t < 3600)


def _gap(kind: str) -> float:
    return random.uniform(*_GAPS.get(kind, _GAPS["info"]))


# --- The gate -------------------------------------------------------------------------

_turn: asyncio.Lock | None = None


async def wait_turn(kind: str, urgent: bool = False) -> None:
    """Wait until this request may go to YouTube, then mark it as sent. Raises
    YouTubeResting during a rest (unless urgent). Requests take turns, in order."""
    global _turn
    if _turn is None:
        _turn = asyncio.Lock()
    lane = lane_of(kind)
    async with _turn:
        left = resting_for(lane)
        if left > 0 and not urgent:
            raise YouTubeResting(left)
        gap = _gap(kind)
        with _state_lock:
            wait = _load()["last_at"] + gap - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        left = resting_for(lane)  # a block reported while we waited
        if left > 0 and not urgent:
            raise YouTubeResting(left)
        with _state_lock:
            st = _load()
            now = time.time()
            st["last_at"] = now
            if kind == "download":
                st["downloads"] = [t for t in st["downloads"] if now - t < 3600] + [now]
            _save()


def reset_for_tests(path: Path | None = None) -> None:
    """Start from nothing (and keep state at `path`)."""
    global _state, _turn, GATE_PATH
    _state = None
    _turn = None
    if path is not None:
        GATE_PATH = path

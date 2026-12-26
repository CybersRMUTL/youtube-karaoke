"""YouTube search, stream resolution, and karaoke subtitle extraction via yt-dlp."""

from __future__ import annotations

import asyncio
import contextvars
import html
import json
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from typing import Any, Callable

import httpx
import yt_dlp
from yt_dlp.utils.networking import std_headers as _ytdlp_headers

from app import youtube_account
from app import youtube_gate as gate
from app.youtube_gate import YouTubeResting

from app.lyrics_service import (
    FIRST_NAME_SCORE,
    _artist_match_score,
    align_lines_to_vocals,
    compute_auto_offset_ms,
    get_lrclib_by_id,
    parse_lrc,
    parse_plain_lyrics,
    refine_lines_with_vocals,
    apply_singer_marks,
    search_lrclib,
    split_singer_mark,
    text_in_script,
)

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")

KARAOKE_KEYWORDS = (
    "karaoke",
    "คาราโอเกะ",
    "backing track",
    "instrumental",
    "off vocal",
    "minus one",
    "no vocal",
    "sing along",
    "ดนตรี",
    "ไม่มีเสียงร้อง",
    "ตัดเสียงร้อง",
)

PREFERRED_LANGS = ("th", "en", "ja", "ko", "zh", "zh-Hans", "zh-Hant")

_INFO_CACHE_TTL_SEC = 900  # 15 minutes
_LIMITED_RETRY_S = 180  # YouTube limiting this address: ask again after this long
_DOWNLOAD_WAIT_S = 300  # lyrics wait this long for a song's download to keep its details
_info_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_sub_cache: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache"


CACHE_GB_DEFAULT = 20.0
CACHE_GB_MIN = 1.0
CACHE_GB_MAX = 4000.0


def cache_limit_gb() -> tuple[float, str]:
    """Disk space the song cache may use, in GB, and where that comes from: "settings"
    (set in Control > ตั้งค่า > ระบบ), "env" (KARAOKE_CACHE_GB) or "default". A song
    takes ~50 MB at 360p, ~150 MB at 1080p and ~400 MB at 4K, so the default 20 GB keeps
    ~130 songs at 1080p or ~50 at 4K."""
    saved = _read_settings().get("cache_gb")
    if isinstance(saved, (int, float)) and CACHE_GB_MIN <= saved <= CACHE_GB_MAX:
        return float(saved), "settings"
    try:
        env = float(os.environ.get("KARAOKE_CACHE_GB", "") or 0)
    except ValueError:
        env = 0
    if env > 0:
        return max(env, 0.5), "env"
    return CACHE_GB_DEFAULT, "default"


def _cache_limit_bytes() -> int:
    return int(cache_limit_gb()[0] * 1024**3)


def set_cache_limit_gb(gb: float) -> list[str]:
    """Save a new limit; a smaller one frees space at once. Returns songs removed."""
    gb = float(gb)
    if not (CACHE_GB_MIN <= gb <= CACHE_GB_MAX):
        raise ValueError(f"cache size must be {CACHE_GB_MIN:g}-{CACHE_GB_MAX:g} GB")
    _save_setting("cache_gb", round(gb, 1))
    return prune_cache()


_download_locks: dict[str, asyncio.Lock] = {}


def validate_video_id(video_id: str) -> str:
    """Validate a YouTube video ID to prevent injection or SSRF."""
    if not VIDEO_ID_RE.match(video_id):
        raise ValueError(f"Invalid YouTube video ID: {video_id!r}")
    return video_id


def is_karaoke_video(title: str, channel: str = "") -> bool:
    """Return True if the video title or channel indicates a karaoke/instrumental track."""
    combined = f"{title} {channel}".lower()
    return any(kw in combined for kw in KARAOKE_KEYWORDS)


def _format_duration(seconds: int | float | None) -> str:
    if not seconds or seconds <= 0:
        return "--:--"
    total = int(seconds)
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _normalize_search_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    vid = entry.get("id")
    if not vid or not VIDEO_ID_RE.match(str(vid)):
        return None
    title = entry.get("title") or "Untitled"
    channel = entry.get("channel") or entry.get("uploader") or "YouTube"
    duration = entry.get("duration")
    thumbnails = entry.get("thumbnails") or []
    thumb_url = (
        thumbnails[-1].get("url")
        if thumbnails
        else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    )
    karaoke = is_karaoke_video(title, channel)
    return {
        "video_id": vid,
        "title": title,
        "channel": channel,
        "duration": int(duration) if duration else 0,
        "duration_text": _format_duration(duration),
        "thumbnail": thumb_url,
        "is_karaoke": karaoke,
    }


def _yt_search_sync(search_query: str, limit: int = 8) -> list[dict[str, Any]]:
    ydl_opts = {
        **_quiet_opts("search"),
        "extract_flat": True,
        "skip_download": True,
        "ignoreerrors": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        result = ydl.extract_info(f"ytsearch{limit}:{search_query}", download=False)
    entries = (result or {}).get("entries") or []
    items: list[dict[str, Any]] = []
    for entry in entries:
        if not entry:
            continue
        norm = _normalize_search_entry(entry)
        if norm:
            items.append(norm)
    return items


# A YouTube link pasted into the search box: the video's id is read from the link here,
# without asking YouTube. Hosts are matched exactly, so "youtube.com.evil" is not one.
_YT_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtube-nocookie.com", "www.youtube-nocookie.com",
}
_YT_PATH_ID = re.compile(r"^/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{11})(?:[/?#]|$)")


def video_id_from_link(text: str) -> str | None:
    """The video id in a YouTube link (watch?v=, youtu.be/, shorts/, embed/, live/, the
    m. and music. sites, with &t= or &list= after it), or None if text isn't one."""
    t = text.strip()
    if not t or any(c.isspace() for c in t):
        return None
    if "://" not in t:
        t = "https://" + t
    try:
        parts = urlsplit(t)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    vid: str | None = None
    if host == "youtu.be":
        vid = parts.path.lstrip("/").split("/")[0]
    elif host in _YT_HOSTS:
        if parts.path.rstrip("/") == "/watch":
            vid = (parse_qs(parts.query).get("v") or [""])[0]
        else:
            m = _YT_PATH_ID.match(parts.path)
            vid = m.group(1) if m else None
    return vid if vid and VIDEO_ID_RE.match(vid) else None


async def _song_from_link(video_id: str) -> dict[str, Any]:
    """A search result for a pasted link. Title and channel come from YouTube's oEmbed
    (a small page request, not the player that yt-dlp asks for); the picture from
    i.ytimg.com. The length is known once the song is downloaded."""
    title, channel = f"YouTube {video_id}", "YouTube"
    try:
        await gate.wait_turn("link")
        async with httpx.AsyncClient(timeout=6.0, headers=_browser_headers()) as client:
            resp = await client.get(
                "https://www.youtube.com/oembed",
                params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"},
            )
        if resp.status_code == 200:
            data = resp.json()
            title = str(data.get("title") or title)
            channel = str(data.get("author_name") or channel)
    except (httpx.HTTPError, ValueError, YouTubeResting):
        pass  # still offer the video: the link alone is enough to play it
    return {
        "video_id": video_id,
        "title": title,
        "channel": channel,
        "duration": 0,
        "duration_text": "",
        "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "is_karaoke": is_karaoke_video(title, channel),
    }


# Search results kept for days, on disk (.cache/search_cache.json), so they last across
# restarts: the same songs are searched party after party, and each search is one or two
# requests to YouTube.
_SEARCH_CACHE_TTL_S = 7 * 24 * 3600
_SEARCH_CACHE_MAX = 2000
_SEARCH_CACHE_PATH = CACHE_DIR / "search_cache.json"
_search_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] | None = None


def _load_search_cache() -> dict[tuple[str, str], tuple[float, dict[str, Any]]]:
    global _search_cache
    if _search_cache is None:
        _search_cache = {}
        try:
            for row in json.loads(_SEARCH_CACHE_PATH.read_text()):
                q, mode, t, result = row
                _search_cache[(str(q), str(mode))] = (float(t), dict(result))
        except (OSError, ValueError, TypeError):
            pass
    return _search_cache


def _save_search_cache() -> None:
    rows = [[q, m, t, r] for (q, m), (t, r) in (_search_cache or {}).items()]
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _SEARCH_CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False))
        tmp.replace(_SEARCH_CACHE_PATH)
    except (OSError, TypeError, ValueError) as exc:
        print(f"[Search] could not keep results: {exc}", flush=True)


async def search_songs(query: str, mode: str = "auto") -> dict[str, Any]:
    """Search YouTube for songs, or take a pasted YouTube link as the one result.
    Search results are kept for 7 days per (query, mode), across restarts."""
    clean_query = query.strip()
    if not clean_query:
        return {"query": "", "mode": mode, "has_karaoke_match": False, "results": []}

    linked = video_id_from_link(clean_query)
    if linked:
        song = await _song_from_link(linked)
        return {
            "query": clean_query,
            "mode": mode,
            "from_link": True,
            "has_karaoke_match": song["is_karaoke"],
            "results": [song],
        }

    key = (" ".join(clean_query.lower().split()), f"{mode}:{SEARCH_RESULTS}")
    now = time.time()
    cache = _load_search_cache()
    hit = cache.get(key)
    if hit and 0 <= now - hit[0] < _SEARCH_CACHE_TTL_S:
        return {**hit[1], "cached": True}
    result = await _search_youtube(clean_query, mode)
    if result["results"]:  # an empty answer may be YouTube refusing: ask again next time
        for k in [k for k, (t, _r) in cache.items() if now - t >= _SEARCH_CACHE_TTL_S]:
            del cache[k]
        if len(cache) >= _SEARCH_CACHE_MAX:
            del cache[min(cache, key=lambda k: cache[k][0])]
        cache[key] = (now, result)
        _save_search_cache()
    return result


# Results asked of YouTube: one page of its search has about 20, so asking for up to 20
# is usually still one request. "auto" asks for karaoke and original clips alike.
SEARCH_RESULTS = 20
_AUTO_EACH = SEARCH_RESULTS // 2


async def _search_once(query: str, limit: int) -> list[dict[str, Any]]:
    """One search request to YouTube, in its turn (youtube_gate)."""
    await gate.wait_turn("search")
    items = await asyncio.to_thread(_yt_search_sync, query, limit)
    if items:
        gate.note_ok("search")
    return items


async def _search_youtube(clean_query: str, mode: str) -> dict[str, Any]:
    """In 'auto' mode, two searches of 10 each: '<query> karaoke' and '<query>' (the
    original/MV, which plays with sweeping subtitle lyrics). Karaoke clips first when
    there are any, else the originals first; up to 20 in all, no clip twice."""

    if mode == "karaoke":
        items = await _search_once(f"{clean_query} karaoke", SEARCH_RESULTS)
        return {
            "query": clean_query,
            "mode": mode,
            "has_karaoke_match": any(i["is_karaoke"] for i in items),
            "results": items,
        }

    if mode == "original":
        items = await _search_once(clean_query, SEARCH_RESULTS)
        return {
            "query": clean_query,
            "mode": mode,
            "has_karaoke_match": any(i["is_karaoke"] for i in items),
            "results": items,
        }

    # Auto mode: run karaoke search first, and also original search if needed
    karaoke_items = await _search_once(f"{clean_query} karaoke", _AUTO_EACH)
    strong_karaoke = [i for i in karaoke_items if i["is_karaoke"]]
    original_items = await _search_once(clean_query, _AUTO_EACH)

    if strong_karaoke:
        seen = {i["video_id"] for i in strong_karaoke}
        merged = list(strong_karaoke)
        for item in karaoke_items + original_items:
            if item["video_id"] not in seen:
                seen.add(item["video_id"])
                merged.append(item)
        return {
            "query": clean_query,
            "mode": "auto",
            "has_karaoke_match": True,
            "results": merged[:SEARCH_RESULTS],
        }

    # No karaoke clip found: the originals first (they play with sweeping subtitle lyrics)
    fallback_items = list(original_items)
    seen = {i["video_id"] for i in fallback_items}
    for item in karaoke_items:
        if item["video_id"] not in seen:
            seen.add(item["video_id"])
            fallback_items.append(item)
    return {
        "query": clean_query,
        "mode": "auto",
        "has_karaoke_match": False,
        "results": fallback_items[:SEARCH_RESULTS],
    }


class _YtDlpLog:
    """yt-dlp's messages: its warnings and errors go to the server log (they say when
    YouTube asks whether we are a bot, or a JS runtime is missing), and one that means
    YouTube is blocking this address makes every request rest (youtube_gate)."""

    _seen: dict[str, float] = {}

    def __init__(self, lane: str = "video") -> None:
        self.lane = lane

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def _show(self, level: str, msg: str) -> None:
        text = str(msg).replace("ERROR: ", "").replace("WARNING: ", "").strip()
        if "cookies are no longer valid" in text.lower():
            youtube_account.mark_invalid()
        if gate.looks_blocked(text):
            gate.note_blocked(text, self.lane)
        now = time.monotonic()
        if now - self._seen.get(text, 0.0) < 600:  # the same line over and over says nothing
            return
        if len(self._seen) > 200:
            self._seen.clear()
        self._seen[text] = now
        print(f"[yt-dlp] {level}: {text[:400]}", flush=True)

    def warning(self, msg: str) -> None:
        self._show("warning", msg)

    def error(self, msg: str) -> None:
        self._show("error", msg)


def _quiet_opts(lane: str = "video") -> dict[str, Any]:
    return {"quiet": True, "noprogress": True, "logger": _YtDlpLog(lane)}


_MIN_NODE = (22, 0)
_js_runtimes_cache: dict[str, dict[str, str]] | None = None


def _js_runtimes() -> dict[str, dict[str, str]]:
    """JavaScript runtimes yt-dlp may use for YouTube's challenges: Deno when installed
    (yt-dlp's first choice), Node 22 or newer. Without one YouTube gives fewer formats and
    blocks more; that is said once in the log rather than silently."""
    global _js_runtimes_cache
    if _js_runtimes_cache is not None:
        return _js_runtimes_cache
    found: dict[str, dict[str, str]] = {}
    deno = shutil.which("deno")
    if deno:
        found["deno"] = {"path": deno}
    node = shutil.which("node")
    if node:
        try:
            out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout
            major, minor = (int(x) for x in out.strip().lstrip("v").split(".")[:2])
            if (major, minor) >= _MIN_NODE:
                found["node"] = {"path": node}
            else:
                print(f"[yt-dlp] Node.js {out.strip()} is too old for YouTube (needs 22+): install Deno or a newer Node", flush=True)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if not found:
        print("[yt-dlp] no JavaScript runtime (Deno, or Node 22+): YouTube downloads may fail or get blocked more", flush=True)
    _js_runtimes_cache = found
    return found


_POT_SERVER_HOME = CACHE_DIR / "bgutil-ytdlp-pot-provider" / "server"


def _pot_extractor_args() -> dict[str, Any]:
    """Use local bgutil PO Token script (Node.js) when built in .cache/, to reduce
    YouTube anonymous bot blocks without needing a signed-in account."""
    if (_POT_SERVER_HOME / "build" / "generate_once.js").is_file():
        return {"youtubepot-bgutilscript": {"server_home": [str(_POT_SERVER_HOME)]}}
    return {}


def _base_ydl_opts() -> dict[str, Any]:
    opts: dict[str, Any] = {**_quiet_opts(), "remote_components": ["ejs:github"]}
    runtimes = _js_runtimes()
    if runtimes:
        opts["js_runtimes"] = runtimes
    pot_args = _pot_extractor_args()
    if pot_args:
        opts["extractor_args"] = pot_args
    return opts


class _AccountRun:
    """One yt-dlp run of the video lane, as the connected YouTube account if there is one
    (yt-dlp reads and renews the cookies in a private copy). Searches never use it: they
    work without, and the account is asked for as little as possible."""

    def __enter__(self) -> dict[str, Any]:
        self.copy = youtube_account.borrow()
        return {"cookiefile": str(self.copy)} if self.copy else {}

    def __exit__(self, *exc: object) -> None:
        if self.copy:
            youtube_account.give_back(self.copy)


def _browser_headers() -> dict[str, str]:
    """Headers for the few requests made without yt-dlp (subtitle files, oEmbed): the
    same browser yt-dlp says it is, not "python-httpx"."""
    return {k: v for k, v in _ytdlp_headers.items() if k in ("User-Agent", "Accept-Language", "Accept")}


def _extract_info_sync(video_id: str) -> dict[str, Any]:
    ydl_opts = {
        **_base_ydl_opts(),
        "skip_download": True,
        "ignore_no_formats_error": True,
    }
    url = f"https://www.youtube.com/watch?v={video_id}"
    with _AccountRun() as account, yt_dlp.YoutubeDL({**ydl_opts, **account}) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise RuntimeError(f"Could not extract info for {video_id}")
    if not info.get("formats") and not info.get("duration"):
        # YouTube is limiting this address: only the web page came back, without the
        # player (no streams, length or subtitle tracks) and with the description in a
        # translation. Deciding a song's language or lyrics from this gets them wrong.
        info["_limited"] = True
    if not info.get("url"):
        # Fallback: pick a direct HTTPS format with both audio and video if available
        for fmt in reversed(info.get("formats") or []):
            if (
                fmt.get("url")
                and fmt.get("vcodec") != "none"
                and fmt.get("acodec") != "none"
                and fmt.get("protocol") in ("https", "http")
            ):
                info["url"] = fmt["url"]
                break
    return info


async def get_video_info(video_id: str, saved_ok: bool = False) -> dict[str, Any]:
    """Get (and cache) full yt-dlp metadata and stream URL for a video.

    saved_ok: a song asked about before may be answered from its details kept on disk
    (.cache/<id>.info.json: title, channel, description, subtitle tracks; no streams),
    so playing it again does not ask YouTube, which blocks addresses that ask too often.
    """
    validate_video_id(video_id)
    now = time.monotonic()
    cached = _info_cache.get(video_id)
    if cached and (now - cached[0]) < (_LIMITED_RETRY_S if cached[1].get("_limited") else _INFO_CACHE_TTL_SEC):
        return cached[1]
    if saved_ok:
        saved = _load_saved_info(video_id)
        if saved:
            return saved
        lock = _download_locks.get(video_id)
        if lock is not None and lock.locked():
            # Being downloaded right now: that download keeps the details, so wait for
            # it rather than ask YouTube twice at once.
            try:
                async with asyncio.timeout(_DOWNLOAD_WAIT_S):
                    async with lock:
                        pass
            except TimeoutError:
                pass
            saved = _load_saved_info(video_id)
            if saved:
                return saved

    await gate.wait_turn("info", urgent=_urgent.get())
    try:
        info = await asyncio.to_thread(_extract_info_sync, video_id)
    except Exception as exc:
        if gate.looks_blocked(str(exc)):
            gate.note_blocked(str(exc))
        raise
    _info_cache[video_id] = (now, info)
    if info.get("_limited"):
        print(f"[YouTube] {video_id}: YouTube is limiting this address (details without the player); trying again later", flush=True)
        gate.note_blocked("details without the player")
        saved = _load_saved_info(video_id)
        if saved:  # an older full answer beats a limited one
            return saved
    else:
        gate.note_ok()
        _remember_song_language(video_id, info)
        _save_info(video_id, info)
    return info


# Parts of a yt-dlp answer not kept on disk: streams and pictures (their addresses expire
# within hours, and they make up most of the size).
_INFO_DROP_KEYS = (
    "formats", "requested_formats", "requested_downloads", "thumbnails", "url",
    "http_headers", "heatmap", "storyboards", "fragments", "manifest_url",
)


def _info_path(video_id: str) -> Path:
    return CACHE_DIR / f"{video_id}.info.json"


def _save_info(video_id: str, info: dict[str, Any]) -> None:
    keep: dict[str, Any] = {k: v for k, v in info.items() if k not in _INFO_DROP_KEYS and not k.startswith("_")}
    for key in ("subtitles", "automatic_captions"):  # only the formats the lyrics use
        tracks = keep.get(key) or {}
        keep[key] = {
            lang: [f for f in fmts if f.get("ext") in ("json3", "vtt")]
            for lang, fmts in tracks.items()
            if isinstance(fmts, list)
        }
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _info_path(video_id).with_suffix(".tmp")
        tmp.write_text(json.dumps(keep, ensure_ascii=False, default=str))
        tmp.replace(_info_path(video_id))
    except (OSError, TypeError, ValueError) as exc:
        print(f"[YouTube] {video_id}: could not keep its details: {exc}", flush=True)


def _load_saved_info(video_id: str) -> dict[str, Any] | None:
    try:
        info = json.loads(_info_path(video_id).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or not (info.get("title") or info.get("duration")):
        return None
    info["_saved"] = True
    try:
        info["_saved_at"] = _info_path(video_id).stat().st_mtime
    except OSError:
        pass
    return info


def _remember_song_language(video_id: str, info: dict[str, Any]) -> None:
    """Thai songs are listened to with the Thai model, every other song the English one."""
    from app import lyric_align_service as la

    la.set_video_language(video_id, "th" if song_is_thai(info) else "en")


# Picture quality the host chose (Control > settings): the tallest picture downloaded.
VIDEO_HEIGHTS = (720, 1080, 1440, 2160)
_SETTINGS_PATH = CACHE_DIR / "settings.json"


def _read_settings() -> dict[str, Any]:
    try:
        return json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _initial_video_height() -> int:
    saved = _read_settings().get("video_height")
    try:
        h = int(saved or os.environ.get("KARAOKE_VIDEO_HEIGHT", "") or 1080)
    except (TypeError, ValueError):
        h = 1080
    return min(VIDEO_HEIGHTS, key=lambda v: abs(v - h))


_video_height = _initial_video_height()


def get_video_height() -> int:
    return _video_height


def set_video_height(height: int) -> None:
    """Remember the picture quality (kept across restarts in .cache/settings.json)."""
    global _video_height
    if height not in VIDEO_HEIGHTS:
        raise ValueError(f"video height must be one of {VIDEO_HEIGHTS}")
    _video_height = height
    _save_setting("video_height", height)


def read_settings() -> dict[str, Any]:
    """Settings kept in .cache/settings.json (also used by main for the HTTPS mode)."""
    return _read_settings()


def save_setting(key: str, value: Any) -> None:
    _save_setting(key, value)


def _save_setting(key: str, value: Any) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        data = _read_settings()
        data[key] = value
        tmp = _SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, _SETTINGS_PATH)
    except OSError as exc:
        print(f"[Settings] could not save {key}: {exc}", flush=True)


# Songs already downloaded below the chosen quality get a sharper picture in the
# background, if the host turns this on: every upgrade is another YouTube download, so
# it is off unless chosen (fewer requests, less chance of the address being blocked).
_picture_upgrades = _read_settings().get("picture_upgrades", False) is True


def get_picture_upgrades() -> bool:
    return _picture_upgrades


def set_picture_upgrades(enabled: bool) -> None:
    global _picture_upgrades
    _picture_upgrades = bool(enabled)
    _save_setting("picture_upgrades", _picture_upgrades)


# Pre-downloading idle playlist songs in the background is off by default so the server
# doesn't silently send YouTube traffic when nobody is queuing those songs.
_playlist_prefetch = _read_settings().get("playlist_prefetch", False) is True


def get_playlist_prefetch() -> bool:
    return _playlist_prefetch


def set_playlist_prefetch(enabled: bool) -> None:
    global _playlist_prefetch
    _playlist_prefetch = bool(enabled)
    _save_setting("playlist_prefetch", _playlist_prefetch)


# Coarse videos (360p, 480p) are upscaled and sharpened live by the Stage's GPU: no
# download, so on unless the host turns it off.
_picture_sharpen = _read_settings().get("picture_sharpen", True) is not False


def get_picture_sharpen() -> bool:
    return _picture_sharpen


def set_picture_sharpen(enabled: bool) -> None:
    global _picture_sharpen
    _picture_sharpen = bool(enabled)
    _save_setting("picture_sharpen", _picture_sharpen)


def _video_only_format(h: int) -> str:
    """The picture stream: H.264 up to 1080p (every browser decodes it, mostly in
    hardware); above 1080p YouTube has only VP9 and AV1, and VP9 first, which more
    machines decode in hardware than AV1."""
    sharp = f"bestvideo[height<={h}][height>1080][vcodec^=vp09]/bestvideo[height<={h}][height>1080][vcodec^=av01]/" if h > 1080 else ""
    return (
        sharp
        + f"bestvideo[height<={min(h, 1080)}][vcodec^=avc1]/"
        f"bestvideo[height<={min(h, 1080)}][ext=mp4]/"
        f"bestvideo[height<={h}]"
    )


def _video_format(h: int | None = None) -> str:
    """yt-dlp format: picture and sound as separate streams, merged into one MP4.

    The single-file formats YouTube still offers stop at 360p, so asking for one first
    gave every song a 360p picture. The picture is capped at the chosen quality.
    """
    h = h or _video_height
    picture = _video_only_format(h).split("/")
    return (
        "/".join(f"{v}+bestaudio[ext=m4a]" for v in picture)
        + f"/bestvideo[height<={h}]+bestaudio/"
        "best[ext=mp4][vcodec!=none][acodec!=none]/"
        "best"
    )


def best_height_available(info: dict[str, Any], cap: int | None = None) -> int:
    """Height of the picture _video_format would pick for this video at quality cap: the
    tallest H.264 up to 1080p, VP9/AV1 above 1080p when cap allows, else any codec.
    (A 1070p VP9 next to an 804p H.264 at cap 1080 means 804p.)"""
    cap = cap or _video_height
    pics = [
        (int(f.get("height") or 0), str(f.get("vcodec") or ""), f.get("ext"))
        for f in info.get("formats") or []
        if f.get("vcodec") not in (None, "none") and f.get("height")
    ]
    sharp = [h for h, c, _ in pics if 1080 < h <= cap and c.startswith(("vp09", "vp9", "av01"))]
    if sharp:
        return max(sharp)
    for ok in (lambda c, e: c.startswith("avc1"), lambda c, e: e == "mp4", lambda c, e: True):
        fit = [h for h, c, e in pics if h <= min(cap, 1080) and ok(c, e)]
        if fit:
            return max(fit)
    return max([h for h, _, _ in pics if h <= cap] or [0])


def _video_sidecar(video_id: str) -> Path:
    return CACHE_DIR / f"{video_id}.video.json"


def _read_sidecar(video_id: str) -> dict[str, Any]:
    try:
        data = json.loads(_video_sidecar(video_id).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def cached_video_height(video_id: str) -> int:
    """Height of the downloaded picture (0 if unknown or not downloaded)."""
    side = _read_sidecar(video_id)
    if side.get("height"):
        return int(side["height"])
    mp4 = CACHE_DIR / f"{video_id}.mp4"
    if not mp4.exists():
        return 0
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=height", "-of", "csv=p=0", str(mp4)],
            capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        h = int(out.splitlines()[0]) if out else 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0
    _write_video_sidecar(video_id, h)
    return h


def _write_video_sidecar(video_id: str, height: int, **extra: Any) -> None:
    data = {**_read_sidecar(video_id), "height": height, **extra}
    try:
        _video_sidecar(video_id).write_text(json.dumps(data))
    except OSError:
        pass


# --- Sharper pictures for songs already downloaded -------------------------------------
# Songs downloaded at a lower quality (before the setting was raised, or as 360p before
# pictures came as their own stream) get a new picture while they wait in the queue. Only
# the picture is downloaded; the sound already there is kept, so the separated vocals and
# the lyric timing made from it stay exact.

_upgrading: set[str] = set()
_UPGRADE_RETRY_S = 1800  # after a failed try (bot check, network) or while the song played
_upgrade_retry_at: dict[str, float] = {}


def is_upgrading(video_id: str | None = None) -> bool:
    return video_id in _upgrading if video_id else bool(_upgrading)


def wants_sharper_picture(video_id: str) -> bool:
    """Downloaded below the chosen quality, and YouTube may have better (not yet found
    to have nothing better at this quality)."""
    if not _picture_upgrades or video_id in _upgrading or not is_media_cached(video_id):
        return False
    if time.monotonic() < _upgrade_retry_at.get(video_id, 0.0):
        return False
    have = cached_video_height(video_id)
    if not have or have >= _video_height:
        return False
    # best_at: quality -> tallest picture found for it (one try per quality, whatever
    # it gave: never download the same song again and again).
    best = _read_sidecar(video_id).get("best_at", {}).get(str(_video_height))
    return best is None


def upgrade_picture(video_id: str, can_replace: Callable[[str], bool]) -> None:
    """In the background (one download at a time), fetch a sharper picture and put it in
    place of the old one, unless can_replace(video_id) is False by then (the song is
    playing: Stage is reading the file)."""
    if video_id in _upgrading:
        return

    async def _run() -> None:
        try:
            async with _background_download(video_id):
                info = await get_video_info(video_id)
                best = best_height_available(info)
                have = cached_video_height(video_id)
                if best <= have:  # nothing sharper: don't ask again at this quality
                    marks = {**_read_sidecar(video_id).get("best_at", {}), str(_video_height): best}
                    _write_video_sidecar(video_id, have, best_at=marks)
                    return
                print(f"[Video] {video_id}: sharper picture {have}p -> {best}p", flush=True)
                await gate.wait_turn("download")
                if not await asyncio.to_thread(_upgrade_picture_sync, video_id, can_replace):
                    _upgrade_retry_at[video_id] = time.monotonic() + _jittered(_UPGRADE_RETRY_S)
        except Exception as exc:
            _upgrade_retry_at[video_id] = time.monotonic() + _jittered(_UPGRADE_RETRY_S)
            print(f"[Video] {video_id}: picture upgrade failed: {exc}", flush=True)
        finally:
            _upgrading.discard(video_id)

    try:
        asyncio.get_running_loop().create_task(_run())
        _upgrading.add(video_id)
    except RuntimeError:
        pass


def _upgrade_picture_sync(video_id: str, can_replace: Callable[[str], bool]) -> bool:
    """Download the sharper picture and swap it in. False if the song was playing by then
    (try again later); True once done."""
    mp4 = CACHE_DIR / f"{video_id}.mp4"
    tpl = str(CACHE_DIR / f"{video_id}.up.%(ext)s")
    merged = CACHE_DIR / f"{video_id}.upmerged.mp4"
    try:
        opts = {
            **_base_ydl_opts(),
            **_download_pacing(),
            "format": _video_only_format(_video_height),
            "outtmpl": tpl,
            "overwrites": True,
        }
        with _AccountRun() as account, yt_dlp.YoutubeDL({**opts, **account}) as ydl:
            ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
        pictures = [p for p in CACHE_DIR.glob(f"{video_id}.up.*") if not p.name.endswith(".part")]
        if not pictures:
            raise RuntimeError("no picture downloaded")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(pictures[0]), "-i", str(mp4),
             "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart",
             str(merged)],
            check=True, capture_output=True, timeout=300,
        )
        old_len, new_len = _media_seconds(mp4), _media_seconds(merged)
        if not old_len or not new_len or abs(old_len - new_len) > 1.5:
            raise RuntimeError(f"new picture is {new_len}s long, the song {old_len}s")
        if not can_replace(video_id):
            print(f"[Video] {video_id}: playing now, keeping the old picture", flush=True)
            return False
        marks = _read_sidecar(video_id).get("best_at", {})
        os.replace(merged, mp4)
        _video_sidecar(video_id).unlink(missing_ok=True)
        h = cached_video_height(video_id)
        _write_video_sidecar(video_id, h, best_at={**marks, str(_video_height): h})
        return True
    finally:
        merged.unlink(missing_ok=True)
        for p in CACHE_DIR.glob(f"{video_id}.up.*"):
            p.unlink(missing_ok=True)


def _media_seconds(path: Path) -> float:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        return float(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


_REQUEST_PAUSE_S = (0.5, 1.5)


def _download_pacing() -> dict[str, Any]:
    """yt-dlp options for a download: a short pause between its requests (page, player,
    formats), so one download isn't a burst of back-to-back requests. Downloads only:
    searches and song details stay quick."""
    return {"sleep_interval_requests": round(random.uniform(*_REQUEST_PAUSE_S), 2)}


def _download_media_sync(video_id: str, dest_path: Path) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp_tpl = str(CACHE_DIR / f"{video_id}.part.%(ext)s")
    ydl_opts = {
        **_base_ydl_opts(),
        **_download_pacing(),
        "format": _video_format(),
        "merge_output_format": "mp4",
        "outtmpl": tmp_tpl,
        "overwrites": True,
    }
    url = f"https://www.youtube.com/watch?v={video_id}"
    with _AccountRun() as account, yt_dlp.YoutubeDL({**ydl_opts, **account}) as ydl:
        info = ydl.extract_info(url, download=True)
    # The download already read the song's details: keep them, so the lyrics don't ask
    # YouTube a second time for the same song.
    if info and info.get("duration"):
        try:
            _save_info(video_id, info)
            _remember_song_language(video_id, info)
        except Exception as exc:
            print(f"[YouTube] {video_id}: could not keep its details: {exc}", flush=True)

    # Move downloaded file to final .mp4 path
    merged = CACHE_DIR / f"{video_id}.part.mp4"
    candidates = [merged] if merged.exists() else list(CACHE_DIR.glob(f"{video_id}.part.*"))
    if not candidates:
        raise RuntimeError(f"Download produced no file for {video_id}")
    candidates[0].replace(dest_path)
    for leftover in CACHE_DIR.glob(f"{video_id}.part.*"):  # a separate stream left behind
        leftover.unlink(missing_ok=True)
    _video_sidecar(video_id).unlink(missing_ok=True)
    cached_video_height(video_id)  # probes the new file and remembers its height

    prune_cache(keep_also={video_id})


def _song_cache_bytes(video_id: str) -> int:
    """Disk space one song takes: its video plus everything made from it."""
    total = 0
    for p in CACHE_DIR.glob(f"{video_id}.*"):
        try:
            if p.is_file():
                total += p.stat().st_size
            elif p.is_dir():
                total += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
        except OSError:
            pass
    return total


def cached_song_files() -> dict[str, dict[str, Any]]:
    """Every song with files in the cache (a video, or only what was made from it):
    video_id -> bytes (all its files), video_bytes, has_video, has_ai, height, used
    (when the video was last played or downloaded, epoch s)."""
    out: dict[str, dict[str, Any]] = {}
    for p in CACHE_DIR.iterdir():
        vid = p.name[:11]
        if len(p.name) < 12 or p.name[11] != "." or not VIDEO_ID_RE.match(vid):
            continue
        e = out.setdefault(
            vid, {"bytes": 0, "video_bytes": 0, "has_video": False, "has_ai": False, "height": None, "used": 0}
        )
        try:
            if p.is_file():
                size = p.stat().st_size
                e["bytes"] += size
                if p.suffix == ".mp4":
                    e["video_bytes"] = size
                    e["has_video"] = size > 0
                    e["used"] = p.stat().st_mtime
            elif p.is_dir():
                e["bytes"] += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                if p.suffix == ".ai":
                    e["has_ai"] = True
        except OSError:
            continue
    for vid, e in out.items():
        try:
            e["height"] = json.loads(_video_sidecar(vid).read_text()).get("height")
        except (OSError, ValueError, AttributeError):
            pass
    return out


def delete_cached_song(video_id: str) -> int:
    """Remove a song's video and everything made from it. Returns bytes freed."""
    validate_video_id(video_id)
    from app.ai_vocal_service import remove_ai_cache

    freed = _song_cache_bytes(video_id)
    (CACHE_DIR / f"{video_id}.mp4").unlink(missing_ok=True)
    _video_sidecar(video_id).unlink(missing_ok=True)
    remove_ai_cache(video_id)
    for p in CACHE_DIR.glob(f"{video_id}.*"):  # anything else made for it
        if p.is_file():
            p.unlink(missing_ok=True)
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    _info_cache.pop(video_id, None)
    return freed


def prune_cache(keep_also: set[str] | None = None) -> list[str]:
    """Free space when the cache is over its limit: remove the songs played longest ago,
    but never one that is playing, queued or in a playlist (it would have to download,
    separate and sync again). Returns the removed video ids."""
    keep = set(_cache_protector() if _cache_protector else set()) | set(keep_also or ())
    songs = [p for p in CACHE_DIR.glob("*.mp4") if VIDEO_ID_RE.match(p.stem)]
    sizes = {p.stem: _song_cache_bytes(p.stem) for p in songs}
    total = sum(sizes.values())
    limit = _cache_limit_bytes()
    removed: list[str] = []
    if total <= limit:
        return removed
    from app.ai_vocal_service import remove_ai_cache

    for p in sorted(songs, key=lambda p: p.stat().st_mtime):  # least recently used first
        if total <= limit:
            break
        if p.stem in keep:
            continue
        p.unlink(missing_ok=True)
        _video_sidecar(p.stem).unlink(missing_ok=True)
        for path in (_info_path(p.stem), _tracks_path(p.stem), _lyrics_path(p.stem)):
            path.unlink(missing_ok=True)
        remove_ai_cache(p.stem)
        total -= sizes[p.stem]
        removed.append(p.stem)
    if total > limit:
        print(
            f"[Cache] {total / 1024**3:.1f} GB in use, over the {limit / 1024**3:.1f} GB limit, "
            "but every remaining song is queued or in a playlist (raise it in Control > ตั้งค่า > ระบบ)",
            flush=True,
        )
    return removed


async def ensure_media_cached(video_id: str, urgent: bool = False) -> Path:
    """Download and cache the playable MP4 locally so Stage <video> streams with zero 403s.
    The download waits its turn with YouTube (youtube_gate); urgent (Stage needs the song
    now) keeps the gap but does not wait out a rest after a block."""
    validate_video_id(video_id)
    dest_path = CACHE_DIR / f"{video_id}.mp4"
    if dest_path.exists() and dest_path.stat().st_size > 0:
        dest_path.touch()
        return dest_path

    lock = _download_locks.setdefault(video_id, asyncio.Lock())
    async with lock:
        if dest_path.exists() and dest_path.stat().st_size > 0:
            return dest_path
        await gate.wait_turn("download", urgent=urgent)
        try:
            await asyncio.to_thread(_download_media_sync, video_id, dest_path)
        except Exception as exc:
            if gate.looks_blocked(str(exc)):
                gate.note_blocked(str(exc))
            raise
        gate.note_ok()
    return dest_path


_cache_protector: Callable[[], set[str]] | None = None
_prefetching: set[str] = set()


def set_cache_protector(fn: Callable[[], set[str]] | None) -> None:
    """Register a callable naming video ids whose files must not be pruned (the room and
    the playlists)."""
    global _cache_protector
    _cache_protector = fn


def is_downloading() -> bool:
    return bool(_prefetching)


def downloads_backing_off() -> bool:
    """True while a recent download failed and is waiting to retry: YouTube may be asking
    whether we are a bot, so this is no time to fetch more."""
    if gate.is_resting():
        return True
    now = time.monotonic()
    return any(retry_at > now for _n, retry_at in _prefetch_failures.values())


def download_state(video_id: str) -> tuple[str, int] | None:
    """Where a song's download stands, for the queue: None once it is downloaded;
    ("queued", 0) waiting for the download before it; ("downloading", 0); ("retry", seconds) after a failed try (YouTube may be asking
    whether we are a bot); ("waiting", 0) when no download has started."""
    if is_media_cached(video_id):
        return None
    lock = _download_locks.get(video_id)
    if video_id in _waiting_download:
        return ("queued", 0)
    if video_id in _prefetching or (lock is not None and lock.locked()):
        return ("downloading", 0)
    failed = _prefetch_failures.get(video_id)
    if failed and failed[1] > time.monotonic():
        return ("retry", max(1, round(failed[1] - time.monotonic())))
    # Its wait after a failed try is over: it is tried again when it comes near its turn
    # (or now, if it already is). Until then it is waiting, not "retrying in 1 second".
    rest = gate.resting_for()
    if rest > 0:
        return ("retry", int(rest))
    return ("waiting", 0)


def is_media_cached(video_id: str) -> bool:
    p = CACHE_DIR / f"{video_id}.mp4"
    return p.exists() and p.stat().st_size > 0


_PREFETCH_RETRY_S = (15, 60, 180, 600)  # wait before retrying a failed download (±30%)
_JITTER = 0.3  # waits vary this much either way: the same wait every time is a pattern


def _jittered(seconds: float) -> float:
    """seconds, give or take 30% (the same on average)."""
    return seconds * random.uniform(1 - _JITTER, 1 + _JITTER)
_prefetch_failures: dict[str, tuple[int, float]] = {}  # video_id -> (failures, retry at)


# Background downloads (queued songs, picture upgrades) go one at a time, a few seconds
# apart: several at once from one address is what YouTube's bot check looks for. A song
# Stage needs right now (/api/stream) doesn't wait for this.
_BACKGROUND_GAP_S = (4.0, 9.0)
# Past this many downloads in the last hour (every kind: background, Stage's own, picture
# upgrades), background downloads go slower instead: how much one address fetches in a
# while is what YouTube looks at most. Songs keep their queue order.
_HOURLY_DOWNLOADS = 25
_BUSY_GAP_S = (60.0, 150.0)


def downloads_last_hour() -> int:
    """Downloads started in the last hour (kept on disk by youtube_gate: a restart
    doesn't reset it)."""
    return gate.downloads_last_hour()


def _background_gap() -> float:
    gap = _BUSY_GAP_S if downloads_last_hour() >= _HOURLY_DOWNLOADS else _BACKGROUND_GAP_S
    return random.uniform(*gap)
_background_lock: asyncio.Lock | None = None
_background_last = 0.0
_waiting_download: set[str] = set()


class _background_download:
    def __init__(self, video_id: str = "") -> None:
        self.video_id = video_id

    async def __aenter__(self) -> None:
        global _background_lock
        if _background_lock is None:
            _background_lock = asyncio.Lock()
        _waiting_download.add(self.video_id)
        try:
            await _background_lock.acquire()
        finally:
            _waiting_download.discard(self.video_id)
        gap = _background_gap()
        if gap > _BACKGROUND_GAP_S[1]:
            print(
                f"[Download] {downloads_last_hour()} downloads in the last hour: next in ~{gap:.0f}s",
                flush=True,
            )
        wait = _background_last + gap - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)

    async def __aexit__(self, *exc: Any) -> None:
        global _background_last
        _background_last = time.monotonic()
        assert _background_lock is not None
        _background_lock.release()


def prefetch_media(video_id: str) -> None:
    """Fire-and-forget background prefetch for queued songs (once at a time per song).
    After a failure (YouTube's "confirm you're not a bot", a network error) the song waits
    longer each time before the next try: retrying every couple of seconds is exactly
    what gets the room flagged as a bot."""
    if video_id in _prefetching:
        return
    failed = _prefetch_failures.get(video_id)
    if failed and time.monotonic() < failed[1]:
        return
    if gate.is_resting():
        return

    async def _run() -> None:
        try:
            async with _background_download(video_id):
                await ensure_media_cached(video_id)
            _prefetch_failures.pop(video_id, None)
        except YouTubeResting:
            pass  # every song waits for the rest to end: not this song's failure
        except Exception as exc:
            n = (_prefetch_failures.get(video_id, (0, 0.0))[0]) + 1
            wait = _jittered(_PREFETCH_RETRY_S[min(n, len(_PREFETCH_RETRY_S)) - 1])
            _prefetch_failures[video_id] = (n, time.monotonic() + wait)
            print(f"[Prefetch] {video_id} failed (try {n}, next in {wait:.0f}s): {exc}", flush=True)
        finally:
            _prefetching.discard(video_id)

    try:
        asyncio.get_running_loop().create_task(_run())
        _prefetching.add(video_id)
    except RuntimeError:
        pass


def get_available_subtitle_tracks(info: dict[str, Any]) -> list[dict[str, str]]:
    """List available manual and automatic subtitle languages."""
    tracks: list[dict[str, str]] = []
    seen: set[str] = set()
    for source_key, source_label in (("subtitles", "manual"), ("automatic_captions", "auto")):
        sub_map = info.get(source_key) or {}
        for lang_code in sub_map:
            if lang_code == "live_chat" or lang_code in seen:
                continue
            seen.add(lang_code)
            tracks.append({"lang": lang_code, "source": source_label})
    return tracks


def _lang_base(lang: str) -> str:
    """'en-US' -> 'en', 'zh-Hans' -> 'zh', 'en-orig' -> 'en'."""
    return (lang or "").split("-")[0].lower()


def get_original_language(info: dict[str, Any]) -> str | None:
    """Best guess of the language actually sung/spoken in the video (base code)."""
    auto = info.get("automatic_captions") or {}
    # YouTube's own speech recognition track is tagged '<lang>-orig'; the rest are machine translations.
    for key in auto:
        if key.endswith("-orig"):
            return _lang_base(key)
    lang = info.get("language")
    return _lang_base(lang) if lang else None


def _match_lang(sub_map: dict[str, Any], base: str) -> str | None:
    """Return the key in sub_map for language `base` (exact code first, then regional variants)."""
    keys = [k for k, fmts in sub_map.items() if fmts and k != "live_chat" and _lang_base(k) == base]
    if not keys:
        return None
    return min(keys, key=lambda k: (k != base, k.endswith("-orig") is False, len(k), k))


FOREIGN_LYRICS_MODES = ("en", "original")
_foreign_lyrics_mode = "en"


def set_foreign_lyrics_mode(mode: str) -> None:
    """How foreign (non-Thai) songs show lyrics: "en" English, or "original" language."""
    global _foreign_lyrics_mode
    if mode not in FOREIGN_LYRICS_MODES:
        raise ValueError(f"unknown foreign lyrics mode: {mode}")
    if mode != _foreign_lyrics_mode:
        _foreign_lyrics_mode = mode
        _sub_cache.clear()


def get_foreign_lyrics_mode() -> str:
    return _foreign_lyrics_mode


def song_is_thai(info: dict[str, Any]) -> bool:
    """Sung in Thai: a Thai title, YouTube hears Thai, or the channel wrote Thai lyrics."""
    if _THAI_RE.search(info.get("title") or ""):
        return True
    if get_original_language(info) == "th":
        return True
    return len(description_lyric_lines(info.get("description") or "")) >= 6


def _artist_hints(info: dict[str, Any]) -> list[str]:
    """Who this video could be by: channel, YouTube Music's artist fields, tags, and the
    pieces of the title ("Song : Artist", "Artist - Song")."""
    hints = [info.get(k) or "" for k in ("channel", "uploader", "artist", "creator")]
    hints += list(info.get("artists") or [])
    hints += [t for t in (info.get("tags") or [])[:20] if isinstance(t, str)]
    hints += re.split(r"\s*[-–—:|]\s+|\s+[-–—:|]\s*", info.get("title") or "")
    return [h for h in hints if h and h.strip()]


def _lrc_artist_confirmed(candidate: dict[str, Any], info: dict[str, Any]) -> bool:
    """The LRCLIB artist is this video's. A stage name that is only the first word of the
    credited name ("Pookie" / "ปุ๊กกี้ ปริศนา พรายแสง") also counts when the title is the
    same song's; a short name inside a longer one ("LISA" / "Gina-Lisa") never does."""
    score = max(
        candidate.get("artist_score", 0),
        _artist_match_score(_artist_hints(info), "", candidate.get("artist_name") or ""),
    )
    if score >= 0.75:
        return True
    return score >= FIRST_NAME_SCORE and candidate.get("title_score", 0) >= 0.9


def _youtube_song_query(info: dict[str, Any]) -> tuple[str, str] | None:
    """YouTube's own song credit ("track" and "artist", from YouTube Music) as a search:
    exact where the video title carries extra words. For a cover the artist is the cover
    singer, so the song name is searched on its own as well (search_lrclib tries each
    part of "artist - track")."""
    track = (info.get("track") or "").strip()
    if not track:
        return None
    artist = (info.get("artist") or info.get("creator") or "").strip()
    artist = re.split(r"\s*,\s*", artist)[0] if artist else ""
    return (f"{artist} - {track}" if artist else track), artist


async def _search_lrclib_for_video(
    info: dict[str, Any], duration: int | None, script: str | None
) -> list[dict[str, Any]]:
    """LRCLIB hits for this video: from YouTube's song credit first, then from the title.
    Each hit once, in that order, so listening checks the credited song first."""
    title = info.get("title") or ""
    channel_hint = info.get("channel") or info.get("uploader") or ""
    searches: list[tuple[str, str]] = []
    credit = _youtube_song_query(info)
    if credit:
        searches.append((credit[0], credit[1] or channel_hint))
    if title:
        searches.append((title, channel_hint))
    found: list[list[dict[str, Any]]] = []
    for query, artist in searches:
        try:
            found.append(
                await search_lrclib(query, target_duration=duration, target_artist=artist, script=script)
            )
        except Exception:
            found.append([])
    # The credit's best few, then the title's, then the rest: only the first few are
    # listened to, and a credit can be wrong too.
    order = found[0][:3] + [h for hits in found[1:] for h in hits] + found[0][3:] if found else []
    merged: dict[int, dict[str, Any]] = {}
    for hit in order:
        merged.setdefault(hit["id"], hit)
    return list(merged.values())


def lyrics_script_for(info: dict[str, Any]) -> str | None:
    """The script the room reads this song's lyrics in: "thai" for a Thai song; for a
    foreign song "latin" (English) or, if the host chose the original language, None."""
    if song_is_thai(info):
        return "thai"
    return "latin" if _foreign_lyrics_mode == "en" else None


def _lines_in_script(lines: list[dict[str, Any]], script: str | None) -> bool:
    return bool(lines) and text_in_script(" ".join(ln.get("text") or "" for ln in lines), script)


def _pick_subtitle_track(
    info: dict[str, Any],
    requested_lang: str | None = None,
    *,
    allow_auto: bool = True,
) -> tuple[str, str, list[dict[str, Any]]] | None:
    """Pick the best subtitle track (lang, source, format_list).

    Lyrics must be in the language that is sung: translated tracks (manual translations
    such as 'ja' on an English song, or YouTube's machine-translated auto captions) are
    never picked automatically, only when the Host requests that language explicitly.
    """
    manual = info.get("subtitles") or {}
    auto = (info.get("automatic_captions") or {}) if allow_auto else {}

    if requested_lang:
        if requested_lang in manual:
            return requested_lang, "manual", manual[requested_lang]
        if requested_lang in auto:
            return requested_lang, "auto", auto[requested_lang]

    original = get_original_language(info)
    if original:
        key = _match_lang(manual, original)
        if key:
            return key, "manual", manual[key]
        orig_key = f"{original}-orig"
        if auto.get(orig_key):
            return orig_key, "auto", auto[orig_key]
        key = _match_lang(auto, original)
        if key:
            return key, "auto", auto[key]
        # Only translations exist: better to fall back to LRCLIB than show another language.
        return None

    # Language unknown: prefer manual tracks in common languages, then any manual, then ASR.
    for lang in PREFERRED_LANGS:
        key = _match_lang(manual, _lang_base(lang))
        if key:
            return key, "manual", manual[key]
    for lang, fmts in manual.items():
        if lang != "live_chat" and fmts:
            return lang, "manual", fmts
    orig_keys = [k for k in auto if k.endswith("-orig") and auto[k]]
    if len(orig_keys) == 1:
        return orig_keys[0], "auto", auto[orig_keys[0]]
    if len(auto) == 1:
        (only_key, fmts), = auto.items()
        if fmts:
            return only_key, "auto", fmts
    return None


def parse_json3_subtitles(raw_json: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse YouTube json3 subtitle format into karaoke lines with optional word timings."""
    events = raw_json.get("events") or []
    lines: list[dict[str, Any]] = []

    for ev in events:
        segs = ev.get("segs")
        if not segs:
            continue
        t_start = int(ev.get("tStartMs", 0))
        duration = int(ev.get("dDurationMs", 0))
        if duration <= 0:
            duration = 3000

        words: list[dict[str, Any]] = []
        text_parts: list[str] = []

        for idx, seg in enumerate(segs):
            raw_text = seg.get("utf8", "")
            clean_piece = html.unescape(raw_text).replace("\n", " ")
            if not clean_piece.strip() and not text_parts:
                continue
            offset = int(seg.get("tOffsetMs", 0))
            w_start = t_start + offset

            # Estimate word end from next segment's offset or event end
            if idx + 1 < len(segs):
                next_offset = int(segs[idx + 1].get("tOffsetMs", offset + 300))
                w_end = max(w_start + 80, t_start + next_offset)
            else:
                w_end = max(w_start + 120, t_start + duration)

            text_parts.append(clean_piece)
            if clean_piece.strip():
                words.append(
                    {
                        "start_ms": w_start,
                        "end_ms": w_end,
                        "text": clean_piece,
                    }
                )

        full_text = re.sub(r"\s+", " ", "".join(text_parts)).strip()
        if not full_text:
            continue

        lines.append(
            {
                "start_ms": t_start,
                "end_ms": t_start + duration,
                "text": full_text,
                "words": words,
            }
        )

    # Clamp overlapping line end times so display transitions cleanly
    for i in range(len(lines) - 1):
        if lines[i]["end_ms"] > lines[i + 1]["start_ms"]:
            # Only clamp if there is still reasonable duration
            if lines[i + 1]["start_ms"] > lines[i]["start_ms"] + 200:
                lines[i]["end_ms"] = lines[i + 1]["start_ms"]

    return lines


def _vtt_timestamp_to_ms(ts: str) -> int:
    """Convert VTT timestamp (HH:MM:SS.mmm or MM:SS.mmm) to milliseconds."""
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    if len(parts) == 3:
        h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
        return int((h * 3600 + m * 60 + s) * 1000)
    if len(parts) == 2:
        m, s = int(parts[0]), float(parts[1])
        return int((m * 60 + s) * 1000)
    return 0


def parse_vtt_subtitles(vtt_text: str) -> list[dict[str, Any]]:
    """Parse WebVTT subtitle text into karaoke lines."""
    lines: list[dict[str, Any]] = []
    blocks = re.split(r"\r?\n\r?\n", vtt_text.strip())
    ts_re = re.compile(
        r"((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})"
    )
    tag_re = re.compile(r"<[^>]+>")

    for block in blocks:
        block_lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not block_lines:
            continue
        match = None
        text_start_idx = 0
        for idx, ln in enumerate(block_lines):
            m = ts_re.search(ln)
            if m:
                match = m
                text_start_idx = idx + 1
                break
        if not match:
            continue
        start_ms = _vtt_timestamp_to_ms(match.group(1))
        end_ms = _vtt_timestamp_to_ms(match.group(2))
        raw_text = " ".join(block_lines[text_start_idx:])
        clean_text = html.unescape(tag_re.sub("", raw_text))
        clean_text = re.sub(r"\s+", " ", clean_text).strip()
        if not clean_text:
            continue
        # Deduplicate consecutive identical lines (common in auto-VTT roll-up captions)
        if lines and lines[-1]["text"] == clean_text and abs(lines[-1]["end_ms"] - start_ms) < 500:
            lines[-1]["end_ms"] = max(lines[-1]["end_ms"], end_ms)
            continue
        lines.append(
            {
                "start_ms": start_ms,
                "end_ms": max(end_ms, start_ms + 500),
                "text": clean_text,
                "words": [],
            }
        )
    return lines


async def _download_yt_subtitle_lines(fmts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Lines of one YouTube subtitle track, and YouTube's answer: 200 when it gave the
    file, 429 when it is rate-limiting us (everything then rests), 403/404 for an expired
    address, 0 when there was nothing to ask or no answer."""
    fmt_by_ext = {f.get("ext"): f.get("url") for f in fmts if f.get("url")}
    parsers = (("json3", lambda r: parse_json3_subtitles(r.json())), ("vtt", lambda r: parse_vtt_subtitles(r.text)))
    ext = next((e for e, _p in parsers if e in fmt_by_ext), None)
    if ext is None:
        return [], 0
    parse = dict(parsers)[ext]
    try:
        await gate.wait_turn("subtitles", urgent=_urgent.get())
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=_browser_headers()) as client:
            resp = await client.get(fmt_by_ext[ext])
        if resp.status_code == 200:
            gate.note_ok()
            return parse(resp), 200
        print(f"[Subtitles] YouTube subtitle file not available now (HTTP {resp.status_code})", flush=True)
        if resp.status_code == 429:
            gate.note_blocked("subtitle file HTTP 429")
            _subtitles_refused.set(True)
        return [], resp.status_code
    except YouTubeResting as exc:
        _subtitles_refused.set(True)
        print(f"[Subtitles] not asking YouTube now: {exc}", flush=True)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"[Subtitles] YouTube subtitle file not available now ({exc})", flush=True)
    return [], 0


# Set for the lyrics of the song on stage: its requests keep the gap but don't wait out a
# rest (someone is singing now; no lyrics at all would be worse).
_urgent: contextvars.ContextVar[bool] = contextvars.ContextVar("_urgent", default=False)

# Set when YouTube refused a subtitle file during one lyrics check (429, or resting), so
# that check is not taken as "this song has no subtitles".
_subtitles_refused: contextvars.ContextVar[bool] = contextvars.ContextVar("_subtitles_refused", default=False)

# Subtitle-file addresses in kept details stay good for a few hours.
_TRACK_ADDRESS_GOOD_S = 3 * 3600


def _tracks_path(video_id: str) -> Path:
    return CACHE_DIR / f"{video_id}.subs.json"


def _load_saved_tracks(video_id: str) -> dict[str, Any]:
    try:
        data = json.loads(_tracks_path(video_id).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


async def _yt_track_lines(
    video_id: str, info: dict[str, Any], pick: tuple[str, str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Lines of a YouTube subtitle track, from disk if this song's track was downloaded
    before (.cache/<id>.subs.json), so a song played again does not ask YouTube."""
    lang, source, fmts = pick
    key = f"{source}:{lang}"
    saved = _load_saved_tracks(video_id)
    if isinstance(saved.get(key), list):
        return saved[key]
    lines, status = await _download_yt_subtitle_lines(fmts)
    stale = info.get("_saved") and time.time() - float(info.get("_saved_at") or 0) > _TRACK_ADDRESS_GOOD_S
    if status in (403, 404) and stale:
        # Old kept details: the track address expired. Ask YouTube for fresh ones (in
        # turn). Not after a 429 (that is YouTube telling us to stop), and not for
        # details kept minutes ago (asking again would get the same answer).
        try:
            fresh = await get_video_info(video_id)
        except Exception as exc:
            print(f"[Subtitles] {video_id}: could not refresh the track address: {exc}", flush=True)
            fresh = {}
        tracks = fresh.get("subtitles" if source == "manual" else "automatic_captions") or {}
        if not fresh.get("_limited") and tracks.get(lang):
            lines, status = await _download_yt_subtitle_lines(tracks[lang])
    ok = status == 200
    if ok:
        saved = _load_saved_tracks(video_id)
        saved[key] = lines
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = _tracks_path(video_id).with_suffix(".tmp")
            tmp.write_text(json.dumps(saved, ensure_ascii=False))
            tmp.replace(_tracks_path(video_id))
        except OSError as exc:
            print(f"[Subtitles] {video_id}: could not keep the track: {exc}", flush=True)
    return lines


def invalidate_subtitles(video_id: str) -> None:
    """Drop cached subtitle results for video_id (e.g. once its AI vocal map is ready).
    The downloaded tracks and song details stay: rebuilding needs nothing from YouTube."""
    for key in [k for k in _sub_cache if k[0] == video_id]:
        _sub_cache.pop(key, None)
    _lyrics_path(video_id).unlink(missing_ok=True)


# Bump when the way lyrics are chosen changes, so results kept on disk are made again.
_LYRICS_CACHE_VERSION = 3


def _lyrics_path(video_id: str) -> Path:
    return CACHE_DIR / f"{video_id}.lyrics.json"


def _lyrics_key(key: tuple[Any, ...]) -> str:
    return json.dumps([_LYRICS_CACHE_VERSION, *key[1:]])


def saved_lyrics(video_id: str) -> dict[str, Any] | None:
    """The lyrics kept on disk for a song (any language choice), or None: tells a search
    result what subtitles a song played before has, without asking anyone."""
    try:
        data = json.loads(_lyrics_path(video_id).read_text())
    except (OSError, ValueError):
        return None
    for key, result in (data.items() if isinstance(data, dict) else ()):
        if key.startswith(f"[{_LYRICS_CACHE_VERSION},") and isinstance(result, dict) and result.get("has_subtitles"):
            return result
    return None


def _load_saved_lyrics(cache_key: tuple[Any, ...]) -> dict[str, Any] | None:
    try:
        data = json.loads(_lyrics_path(cache_key[0]).read_text())
    except (OSError, ValueError):
        return None
    hit = data.get(_lyrics_key(cache_key)) if isinstance(data, dict) else None
    return hit if isinstance(hit, dict) else None


def _save_lyrics(cache_key: tuple[Any, ...], result: dict[str, Any]) -> None:
    path = _lyrics_path(cache_key[0])
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data[_lyrics_key(cache_key)] = result
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, default=str))
        tmp.replace(path)
    except (OSError, TypeError, ValueError) as exc:
        print(f"[Subtitles] {cache_key[0]}: could not keep the lyrics: {exc}", flush=True)


async def _align_with_vocal_map(
    video_id: str, lines: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Re-time LRC lines using the AI vocal-activity map of this video, if one exists."""
    from app.ai_vocal_service import load_vocal_activity

    vocal_map = load_vocal_activity(video_id)
    if not vocal_map:
        return None
    try:
        return await asyncio.to_thread(
            align_lines_to_vocals,
            lines,
            vocal_map["activity"],
            int(vocal_map.get("frame_ms") or 100),
        )
    except Exception as exc:
        print(f"[Lyrics] Vocal alignment failed for {video_id}: {exc}", flush=True)
        return None


_alignment_requester: Callable[[str], None] | None = None


def set_alignment_requester(fn: Callable[[str], None] | None) -> None:
    """main.py registers how to start pronunciation alignment for a song in the background."""
    global _alignment_requester
    _alignment_requester = fn


_OFFICIAL_CHANNEL_RE = re.compile(
    r"official|records|music|entertainment|grammy|rsmusic|genie|smallroom|spicydisc|"
    r"wayfer|muzik|ค่าย|เพลง",
    re.IGNORECASE,
)
_DESC_SKIP_RE = re.compile(
    r"https?://|www\.|[#@©℗®]|^\W*(?:เนื้อร้อง|คำร้อง|ทำนอง|เรียบเรียง|ศิลปิน|ผลิต|"
    r"เนื้อเพลง|ติดตาม|สั่งซื้อ|ดาวน์โหลด|ฟังเพลง|รับชม|ช่องทาง|ลิขสิทธิ์|lyrics?|music|arrang|"
    r"produc|composer|artist|label|follow|subscribe|official|download|stream|listen)\b",
    re.IGNORECASE,
)
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")


def is_official_channel(info: dict[str, Any]) -> bool:
    """The uploader is the artist or label: YouTube-verified, or a label-style name."""
    if info.get("channel_is_verified"):
        return True
    name = f"{info.get('channel') or ''} {info.get('uploader') or ''}"
    return bool(_OFFICIAL_CHANNEL_RE.search(name))


_SECTION_LABEL_RE = re.compile(r"(\*+|#+(?=\s))\s*(.*)")


def _repeat_marker(line: str) -> list[str] | None:
    """Labels named by a repeat line such as "( * , ** )", "(ซ้ำ **)" or "** x2"."""
    s = re.sub(r"ซ้ำ|ท่อน|repeat|chorus|hook", " ", line, flags=re.IGNORECASE)
    times = 1
    m = re.search(r"[x×]\s*(\d)\s*[\])）】]*\s*$", s, flags=re.IGNORECASE)
    if m:
        times = int(m.group(1))
        s = s[: m.start()]
    tokens = re.sub(r"[\[\]()（）【】,，、&+/]|และ", " ", s).split()
    if tokens and all(re.fullmatch(r"\*+|#+", t) for t in tokens):
        return tokens * min(times, 4)
    return None


_LONG_LYRIC_CHARS = 70  # a description "line" longer than this is several sung lines
_PHRASE_CHARS = 40


def split_long_lyric(line: str) -> list[str]:
    """Some descriptions write a whole verse on one line, its sung phrases separated only
    by spaces. Shown as one line it stays up for half a minute and can't be timed to the
    singing; cut it at the spaces into phrases of about one sung line each."""
    if len(line) <= _LONG_LYRIC_CHARS or " " not in line:
        return [line]
    out: list[str] = []
    cur = ""
    for part in line.split(" "):
        if cur and len(cur) + 1 + len(part) > _PHRASE_CHARS:
            out.append(cur)
            cur = part
        else:
            cur = f"{cur} {part}" if cur else part
    if cur:
        # A short tail joins the phrase before it rather than flashing up alone.
        if out and len(cur) < 8:
            out[-1] = f"{out[-1]} {cur}"
        else:
            out.append(cur)
    return out


def description_lyric_lines(description: str) -> list[tuple[str, int]]:
    """Candidate lyric lines from a video description, with their paragraph number (blank
    lines separate paragraphs): Thai text, no links, credits, tags or 【headings】.
    Sections marked "* ..." / "** ..." are written out again wherever the description
    says to repeat them ("( * , ** )"): the singer sings every chorus, so the lyrics
    must hold every one, or the lines after the first chorus are timed to the wrong words."""
    out: list[tuple[str, int]] = []
    sections: dict[str, list[str]] = {}
    label: str | None = None
    para = 0
    for raw in (description or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip(" \t-–—•")
        if not line:
            para += 1
            label = None
            continue
        repeat = _repeat_marker(line)
        if repeat and not (len(repeat) == 1 and repeat[0] not in sections):
            for name in repeat:
                if sections.get(name):
                    para += 1
                    out.extend((t, para) for t in sections[name])
            para += 1
            label = None
            continue
        m = _SECTION_LABEL_RE.fullmatch(line)
        if m:
            label = m.group(1)
            sections[label] = []
            line = m.group(2).strip()
            if not line:
                continue
        line = line.strip("*")
        if split_singer_mark(line)[0]:
            # "(ญ)" / "ชาย: ..." : a duet mark, kept for apply_singer_marks
            out.append((line, para))
            if label is not None:
                sections[label].append(line)
            continue
        if re.fullmatch(r"[\[【(（].*[\]】)）]", line):
            continue  # a heading such as 【เนื้อเพลง】
        if len(line) < 3 or not _THAI_RE.search(line) or _DESC_SKIP_RE.search(line):
            continue
        if ":" in line and len(line.split(":", 1)[0]) <= 25:
            continue  # "Key: value" credits
        for phrase in split_long_lyric(line):
            out.append((phrase, para))
            if label is not None:
                sections[label].append(phrase)
    return out


async def _lyrics_from_official_description(
    video_id: str, info: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Use the official channel's own lyrics (video description) when the singer is heard
    singing them. Lines outside the sung block (credits, promo) are dropped."""
    if not is_official_channel(info):
        return None
    texts = description_lyric_lines(info.get("description") or "")
    if len(texts) < 6:
        return None
    from app import lyric_align_service as la

    if not la.is_available():
        return None
    emissions = await asyncio.to_thread(la.load_emissions, video_id)
    if emissions is None:
        if _alignment_requester and _ai_stems_ready(video_id):
            _alignment_requester(video_id)  # subtitles reload once it has listened
        return None
    dur_ms = int(info.get("duration") or 0) * 1000 or len(emissions) * la.FRAME_MS
    step = dur_ms / (len(texts) + 1)
    lines = [
        {
            "start_ms": int(step * (i + 0.5)),
            "end_ms": int(step * (i + 1.5)),
            "text": t,
            "words": [],
            "desc_para": para,
        }
        for i, (t, para) in enumerate(texts)
    ]
    lines = apply_singer_marks(lines)
    aligned, status = await asyncio.to_thread(la.align_for_video, video_id, lines, emissions)
    if status != "ok" or not aligned:
        return None
    timed, ctc_info = aligned
    # Keep whole paragraphs the singer was heard singing from; drop the rest (blurbs,
    # credits, promo text that happen to be Thai).
    sung_paras = {ln["desc_para"] for ln in timed if ln.get("timing") == "ctc"}
    kept = [ln for ln in timed if ln["desc_para"] in sung_paras]
    for ln in kept:
        ln.pop("desc_para", None)
    return kept, {**ctc_info, "shown": len(kept), "source": "description"}


def _ai_stems_ready(video_id: str) -> bool:
    try:
        from app.ai_vocal_service import load_manifest

        m = load_manifest(video_id)
        return bool(m and m.get("complete"))
    except Exception:
        return False


_LRC_VERIFY_CANDIDATES = 5  # LRCLIB hits checked against the singer for the best one


async def _refine_with_vocals(video_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """Snap line starts and sweep curves to the singer, using the separated vocal track.

    First pronunciation alignment (lyric text vs. vocal stem, when its model output is
    cached), then loudness-based refinement for whatever lines it couldn't place.
    """
    lines = result.get("lines") or []
    if not lines:
        return result
    from app.ai_vocal_service import load_fine_vocal_db, load_vocal_activity
    from app import lyric_align_service as la

    try:
        data = await asyncio.to_thread(load_fine_vocal_db, video_id)
        if data:
            db, frame_ms = data["db"], int(data["frame_ms"])
        else:
            coarse = load_vocal_activity(video_id)
            if not coarse:
                return result
            # The coarse map is loudness normalised to [0..1] over a 24 dB window.
            db = [a * 24.0 - 30.0 for a in coarse["activity"]]
            frame_ms = int(coarse.get("frame_ms") or 100)
        offset = int(result.get("auto_offset_ms") or 0)
        if offset:  # bake the auto offset in: refined times are absolute
            lines = [
                {
                    **ln,
                    "start_ms": max(0, ln["start_ms"] + offset),
                    "end_ms": max(0, ln["end_ms"] + offset),
                    "words": [
                        {**w, "start_ms": w["start_ms"] + offset, "end_ms": w["end_ms"] + offset}
                        for w in ln.get("words") or []
                    ],
                }
                for ln in lines
            ]
        ctc_info = None
        if la.is_available() and not result.get("pronunciation_aligned"):
            # Match the CTC model to the actual lyrics script (e.g. an English song on a
            # Thai channel like "SHA-LA-LA-LA : Pookie" needs the English model, not Thai).
            if _lines_in_script(lines, "latin") and not _lines_in_script(lines, "thai"):
                ctc_lang = "en"
            elif _lines_in_script(lines, "thai"):
                ctc_lang = "th"
            else:
                ctc_lang = la.language_of(video_id)
            if ctc_lang != la.language_of(video_id):
                la.set_video_language(video_id, ctc_lang)
            emissions = await asyncio.to_thread(la.load_emissions, video_id, ctc_lang)
            if emissions is None:
                if data and _alignment_requester:
                    _alignment_requester(video_id)  # ready in a few seconds; pushes a reload
            else:
                aligned, status = await asyncio.to_thread(
                    la.align_for_video, video_id, lines, emissions, ctc_lang
                )
                if not aligned and status == "weak":
                    # Too little heard to place lines anywhere in the song (a concert:
                    # crowd, echo). Lines are roughly placed by now, so look for each
                    # one near its place instead.
                    aligned = await asyncio.to_thread(
                        la.align_near_for_video, video_id, lines, emissions, ctc_lang
                    )
                elif aligned and status == "partial":
                    # Partial match (e.g. live concert): use the partial anchors as a
                    # guide and search nearby for the remaining missed lines.
                    near = await asyncio.to_thread(
                        la.align_near_for_video, video_id, aligned[0], emissions, ctc_lang
                    )
                    if near and near[1].get("lines", 0) > aligned[1].get("lines", 0):
                        aligned = near
                if aligned:
                    lines, ctc_info = aligned

        whisper_info = None
        from app import whisper_align_service as wa

        if wa.is_available() and result.get("source") != "whisper_asr":
            w_segs = await asyncio.to_thread(wa.load_transcript, video_id)
            if w_segs is None:
                if data and _alignment_requester:
                    _alignment_requester(video_id)
            elif w_segs:
                fused = await asyncio.to_thread(wa.fuse_lyrics_with_whisper, lines, w_segs)
                if fused:
                    lines, whisper_info = fused

        refined = await asyncio.to_thread(refine_lines_with_vocals, lines, db, frame_ms)
    except Exception as exc:
        print(f"[Lyrics] Vocal refinement failed for {video_id}: {exc}", flush=True)
        return result
    if refined:
        lines, info = refined
        info["frame_ms"] = frame_ms
    elif ctc_info or whisper_info:
        info = {}
    else:
        return result
    out = {**result, "lines": lines, "auto_offset_ms": 0, "vocal_refined": info}
    if ctc_info:
        out["pronunciation_aligned"] = ctc_info
    if whisper_info:
        out["whisper_fused"] = whisper_info

    # Automatically tag male / female duet lines from vocal pitch when the lyrics don't
    # already carry (ช)/(ญ) marks (~0.2 s per song, pure numpy on the separated vocal stem).
    if lines and not any(ln.get("singer") for ln in lines):
        try:
            from app.ai_vocal_service import SAMPLE_RATE, load_vocal_prefix
            from app.duet_detect_service import detect_duet_singers, has_duet_hint

            mono, complete = await asyncio.to_thread(load_vocal_prefix, video_id)
            if complete and mono is not None and len(mono) > 0:
                hint_info = _song_hint(video_id) or {}
                saved_info = _load_saved_info(video_id) or {}
                duet_hint = has_duet_hint(
                    hint_info.get("title") or saved_info.get("title") or "",
                    result.get("lrc_track") or "",
                    artist=str(saved_info.get("artist") or ""),
                    artists=saved_info.get("artists") if isinstance(saved_info.get("artists"), list) else None,
                )
                duet = await asyncio.to_thread(
                    detect_duet_singers, lines, mono, SAMPLE_RATE, duet_hint
                )
                if duet:
                    out["lines"], out["duet_detected"] = duet
        except Exception as exc:
            print(f"[Lyrics] Duet detection failed for {video_id}: {exc}", flush=True)

    return out


MIN_READABLE_LINE_MS = 600


def _drop_unreadable_lines(result: dict[str, Any]) -> dict[str, Any]:
    """Re-timed lyrics (by listening or by loudness) must stay readable: a line squeezed
    into a blink, or placed where nothing is sung, only flashes past and looks like
    another song's words. Lines the singer was clearly heard singing ("ctc") are kept."""
    if not (result.get("pronunciation_aligned") or result.get("vocal_refined") or result.get("vocal_aligned")):
        return result
    lines = result.get("lines") or []
    kept = [
        ln
        for ln in lines
        if ln.get("timing") == "ctc"
        or ln["end_ms"] - ln["start_ms"] >= MIN_READABLE_LINE_MS
        or len((ln.get("text") or "").strip()) <= 4
    ]
    if len(kept) == len(lines):
        return result
    return {**result, "lines": kept, "dropped_unreadable": len(lines) - len(kept)}


# --- Subtitles the host marked as wrong for a song ("ซับไม่ตรง" in Control) -------------
# video_id -> source keys never used for that song again: "youtube_manual:th",
# "lrclib:<id>", "description", "youtube_auto:th". Kept in .cache/bad_subtitles.json.
_BAD_SUBS_PATH = CACHE_DIR / "bad_subtitles.json"
_bad_subs: dict[str, list[str]] | None = None


def _load_bad_subs() -> dict[str, list[str]]:
    global _bad_subs
    if _bad_subs is None:
        try:
            raw = json.loads(_BAD_SUBS_PATH.read_text(encoding="utf-8"))
            _bad_subs = {k: [str(x) for x in v] for k, v in raw.items() if isinstance(v, list)}
        except (OSError, ValueError, AttributeError):
            _bad_subs = {}
    return _bad_subs


def _save_bad_subs() -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _BAD_SUBS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_load_bad_subs(), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _BAD_SUBS_PATH)
    except OSError as exc:
        print(f"[Subtitles] could not save the wrong-subtitle marks: {exc}", flush=True)


def bad_subtitle_sources(video_id: str) -> list[str]:
    return list(_load_bad_subs().get(video_id, []))


def mark_subtitles_bad(video_id: str, source_key: str) -> None:
    """Never use this source for this song again, and look for its subtitles afresh."""
    marks = _load_bad_subs().setdefault(video_id, [])
    if source_key and source_key not in marks:
        marks.append(source_key)
        _save_bad_subs()
    invalidate_subtitles(video_id)


def clear_bad_subtitles(video_id: str) -> None:
    if _load_bad_subs().pop(video_id, None) is not None:
        _save_bad_subs()
    invalidate_subtitles(video_id)


# --- Custom lyrics pasted by the host (timed automatically via CTC / Whisper) -----------
_CUSTOM_LYRICS_PATH = CACHE_DIR / "custom_lyrics.json"
_custom_lyrics: dict[str, str] | None = None


def _load_custom_lyrics() -> dict[str, str]:
    global _custom_lyrics
    if _custom_lyrics is None:
        try:
            raw = json.loads(_CUSTOM_LYRICS_PATH.read_text(encoding="utf-8"))
            _custom_lyrics = {k: str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}
        except (OSError, ValueError, AttributeError):
            _custom_lyrics = {}
    return _custom_lyrics


def _save_custom_lyrics() -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _CUSTOM_LYRICS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_load_custom_lyrics(), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _CUSTOM_LYRICS_PATH)
    except OSError as exc:
        print(f"[Subtitles] could not save custom lyrics: {exc}", flush=True)


def get_custom_lyrics(video_id: str) -> str | None:
    return _load_custom_lyrics().get(video_id)


def set_custom_lyrics(video_id: str, text: str) -> None:
    """Save host-pasted lyrics for a song and rebuild its timed subtitles."""
    validate_video_id(video_id)
    cleaned = text.strip()
    if not cleaned:
        clear_custom_lyrics(video_id)
        return
    _load_custom_lyrics()[video_id] = cleaned
    _save_custom_lyrics()
    # Unmark "custom" from bad sources if it was previously flagged
    marks = _load_bad_subs().get(video_id)
    if marks and "custom" in marks:
        marks.remove("custom")
        _save_bad_subs()
    invalidate_subtitles(video_id)


def clear_custom_lyrics(video_id: str) -> None:
    validate_video_id(video_id)
    if _load_custom_lyrics().pop(video_id, None) is not None:
        _save_custom_lyrics()
    invalidate_subtitles(video_id)


async def get_subtitles(
    video_id: str,
    lang: str | None = None,
    lrc_id: int | None = None,
    urgent: bool = False,
) -> dict[str, Any]:
    """Fetch karaoke lyrics with priority:
    1. Explicit LRCLIB ID (if Host selected one)
    2. YouTube Manual Subtitles (non-ASR)
    3. LRCLIB Synced LRC (ranked by duration match + auto-offset via YT vocal start)
    4. YouTube Automatic Captions (ASR fallback)
    """
    cache_key = (video_id, lang, lrc_id, _foreign_lyrics_mode)
    now = time.monotonic()
    cached_sub = _sub_cache.get(cache_key)
    ttl = _LIMITED_RETRY_S if cached_sub and cached_sub[1].get("limited") else _INFO_CACHE_TTL_SEC
    if cached_sub and (now - cached_sub[0]) < ttl:
        return cached_sub[1]
    saved = _load_saved_lyrics(cache_key)
    if saved:  # chosen and timed before: no need to ask YouTube or LRCLIB again
        from app import whisper_align_service as wa

        if (
            saved.get("has_subtitles")
            and not saved.get("whisper_fused")
            and saved.get("source") != "whisper_asr"
            and wa.is_available()
            and _ai_stems_ready(video_id)
            and _alignment_requester
        ):
            _alignment_requester(video_id)
        _sub_cache[cache_key] = (now, saved)
        return saved

    _subtitles_refused.set(False)
    # While YouTube blocks us, lyrics never ask it (not even for the song on stage):
    # they come from elsewhere (_fetch_subtitles_uncached), the video still plays.
    _urgent.set(urgent and not gate.is_resting())
    try:
        result = await _fetch_subtitles_uncached(video_id, lang=lang, lrc_id=lrc_id)
    except YouTubeResting:
        _subtitles_refused.set(True)
        result = _limited_subtitles(video_id)
    if _subtitles_refused.get() and not result.get("has_subtitles"):
        result["limited"] = True  # YouTube said "not now", not "no subtitles": ask later
    result["bad_sources"] = len(bad_subtitle_sources(video_id))
    result = await _refine_with_vocals(video_id, result)
    result = _drop_unreadable_lines(result)
    _sub_cache[cache_key] = (now, result)
    if result.get("has_subtitles") and not result.get("limited"):
        _save_lyrics(cache_key, result)
    return result


def _limited_subtitles(video_id: str) -> dict[str, Any]:
    return {
        "video_id": video_id,
        "has_subtitles": False,
        "limited": True,
        "language": None,
        "source": None,
        "duration_match": None,
        "auto_offset_ms": 0,
        "lrc_track": None,
        "available_languages": [],
        "lines": [],
    }


# What the room knows about a song without asking YouTube (main sets it: the queue and
# the library), so lyrics can be looked for while YouTube is blocking us.
_song_hint: Callable[[str], dict[str, Any] | None] = lambda _vid: None


def set_song_hint_provider(provider: Callable[[str], dict[str, Any] | None]) -> None:
    global _song_hint
    _song_hint = provider


def _info_without_youtube(video_id: str, limited: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The song's title, channel and length from the room (or what a limited reply did
    say), with no subtitle tracks: enough to look for its lyrics on LRCLIB."""
    hint = _song_hint(video_id) or {}
    limited = limited or {}
    title = hint.get("title") or limited.get("title") or ""
    if not title:
        return None
    return {
        "id": video_id,
        "title": title,
        "channel": hint.get("channel") or limited.get("channel") or limited.get("uploader") or "",
        "duration": int(hint.get("duration") or limited.get("duration") or 0),
        "_without_youtube": True,
    }


async def _fetch_subtitles_uncached(
    video_id: str,
    lang: str | None = None,
    lrc_id: int | None = None,
) -> dict[str, Any]:
    # Hybrid: YouTube's details and subtitle tracks when YouTube lets us; while it blocks
    # us, the lyrics are looked for elsewhere at once (LRCLIB, timed by listening to the
    # singer) instead of waiting, and nothing more is asked of YouTube.
    try:
        info = await get_video_info(video_id, saved_ok=True)
    except YouTubeResting:
        info = {"_limited": True}
    if info.get("_limited"):
        offline = _info_without_youtube(video_id, info)
        if offline is None:
            if lrc_id is None:
                # Not "no lyrics": nothing can be decided without a title. Asked again later.
                return _limited_subtitles(video_id)
        else:
            _subtitles_refused.set(True)  # nothing found now is not "no lyrics": ask later
            print(
                f"[Subtitles] {video_id}: no lyrics kept yet; looking on LRCLIB"
                " (YouTube is not asked while it is resting)",
                flush=True,
            )
            info = offline
    available = get_available_subtitle_tracks(info)
    bad = set(bad_subtitle_sources(video_id))  # sources the host marked as wrong for this song
    yt_duration = int(info.get("duration") or 0)
    yt_duration_ms = yt_duration * 1000 if yt_duration else None

    # Helper to grab YT auto lines for auto-offset anchor
    async def _get_yt_anchor_lines() -> list[dict[str, Any]]:
        auto_pick = _pick_subtitle_track(info, lang, allow_auto=True)
        if not auto_pick:
            return []
        return await _yt_track_lines(video_id, info, auto_pick)

    # 1. Explicit LRCLIB selection
    if lrc_id is not None:
        record = await get_lrclib_by_id(lrc_id)
        if record:
            lines = parse_lrc(record["synced_lyrics"], yt_duration_ms)
            aligned = await _align_with_vocal_map(video_id, lines) if lines else None
            if aligned:
                lines, align_info = aligned
                auto_offset = 0
            else:
                align_info = None
                yt_lines = await _get_yt_anchor_lines() if lines else []
                auto_offset = compute_auto_offset_ms(
                    lines, yt_lines, yt_duration, record.get("duration")
                )
            return {
                "video_id": video_id,
                "has_subtitles": len(lines) > 0,
                "language": "lrc",
                "source": "lrclib",
                "duration_match": "manual",
                "auto_offset_ms": auto_offset,
                "vocal_aligned": align_info,
                "lrc_track": f"{record['track_name']} — {record['artist_name']}",
                "source_key": f"lrclib:{record.get('id', lrc_id)}",
                "available_languages": available,
                "lines": lines,
            }

    # 1.5 Custom lyrics pasted by the Host (timed automatically by CTC / Whisper)
    custom_text = get_custom_lyrics(video_id)
    if custom_text and "custom" not in bad:
        lines = parse_plain_lyrics(custom_text, yt_duration_ms)
        if lines:
            return {
                "video_id": video_id,
                "has_subtitles": True,
                "language": "custom",
                "source": "custom",
                "source_key": "custom",
                "duration_match": "exact",
                "auto_offset_ms": 0,
                "lrc_track": "เนื้อเพลงที่วางเอง (จับเวลาอัตโนมัติ)",
                "available_languages": available,
                "lines": lines,
            }

    # Every source below must give lyrics in the script the room reads for this song: a
    # Thai song in Thai, a foreign song in English (or its own language, if the host chose
    # that). Better no lyrics than lyrics in the wrong language. A track the host picked
    # by hand (lang) is shown as it is.
    script = None if lang else lyrics_script_for(info)

    # 2. YouTube Manual Subtitles (human-authored)
    manual_pick = _pick_subtitle_track(info, lang, allow_auto=False)
    if script == "latin" and not (manual_pick and _lang_base(manual_pick[0]) == "en"):
        en_key = _match_lang(info.get("subtitles") or {}, "en")
        if en_key:  # a foreign song shown in English: its English track, even a translation
            manual_pick = (en_key, "manual", (info.get("subtitles") or {})[en_key])
    if manual_pick and f"youtube_manual:{manual_pick[0]}" in bad:
        manual_pick = None
    if manual_pick:
        picked_lang, _src, fmts = manual_pick
        lines = apply_singer_marks(await _yt_track_lines(video_id, info, manual_pick))
        if _lines_in_script(lines, script):
            return {
                "video_id": video_id,
                "has_subtitles": True,
                "language": picked_lang,
                "source": "youtube_manual",
                "source_key": f"youtube_manual:{picked_lang}",
                "duration_match": "exact",
                "auto_offset_ms": 0,
                "lrc_track": None,
                "available_languages": available,
                "lines": lines,
            }

    async def _lrclib_result(best: dict[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
        # Only run coarse loudness-based tempo/section scaling (align_lines_to_vocals)
        # when CTC pronunciation alignment won't run: a wrong loudness scale (e.g. 0.82x)
        # corrupts the studio tempo used to interpolate unmatched lines between CTC anchors.
        from app import lyric_align_service as la

        has_ctc = la.is_available() and await asyncio.to_thread(la.load_emissions, video_id) is not None
        aligned = None if has_ctc else await _align_with_vocal_map(video_id, lines)
        if aligned:
            lines, align_info = aligned
            auto_offset = 0
        else:
            align_info = None
            yt_lines = await _get_yt_anchor_lines()
            auto_offset = compute_auto_offset_ms(lines, yt_lines, yt_duration, best.get("duration"))
        return {
            "video_id": video_id,
            "has_subtitles": True,
            "language": "lrc",
            "source": "lrclib",
            "duration_match": best["duration_match"],
            "duration_diff": best.get("duration_diff"),
            "auto_offset_ms": auto_offset,
            "vocal_aligned": align_info,
            "lrc_track": f"{best['track_name']} — {best['artist_name']}",
            "source_key": f"lrclib:{best.get('id')}",
            "available_languages": available,
            "lines": lines,
        }

    lrc_pick = None
    # 3. LRCLIB Synced LRC
    title = info.get("title") or ""
    channel_hint = info.get("channel") or info.get("uploader") or ""
    if title:
        lrc_candidates = [
            c
            for c in await _search_lrclib_for_video(info, yt_duration or None, script)
            if f"lrclib:{c.get('id')}" not in bad
        ]
        from app import lyric_align_service as la

        emissions = (
            await asyncio.to_thread(la.load_emissions, video_id) if la.is_available() else None
        )
        # Listen to the singer and take the hit that is best confirmed, not simply the
        # first: "ok" (heard and timed) beats "partial" (timed from fewer lines that agree)
        # beats "weak" (not contradicted, little heard),
        # which beats "not_thai" (can't be judged). "no_match" (Thai words the singer
        # isn't singing: another song) is never shown.
        rank = {"ok": 0, "partial": 1, "weak": 2, "not_thai": 3}
        rejected: list[str] = []
        lrc_pick: tuple[int, dict[str, Any], list[dict[str, Any]], int] | None = None
        for best in lrc_candidates[: (_LRC_VERIFY_CANDIDATES if emissions is not None else 1)]:
            lines = parse_lrc(best["synced_lyrics"], yt_duration_ms)
            if not lines:
                continue
            if lrc_pick and lrc_pick[0] == 0 and len(lines) <= len(lrc_pick[2]):
                # Already heard one: only fuller lyrics (repeats written out) can beat it.
                continue
            status = "unverified"
            _res = None
            if emissions is not None:
                _res, status = await asyncio.to_thread(
                    la.align_for_video, video_id, lines, emissions
                )
                if status == "no_match":
                    rejected.append(f"{best['track_name']} — {best['artist_name']}")
                    continue
            if status in ("not_thai", "unverified") and not _lrc_artist_confirmed(best, info):
                # Can't listen to check these lyrics (not Thai, or no audio yet), so the
                # artist must be this video's: a bare title like "Ding Dong" also finds
                # other artists' songs of that name.
                rejected.append(f"{best['track_name']} — {best['artist_name']} (artist)")
                continue
            r = rank.get(status, 4)
            heard = int((_res[1] or {}).get("lines") or 0) if _res else 0
            # The best confirmed; between two "ok", the one with more lines heard sung (one
            # upload writes every chorus out, another only once).
            if lrc_pick is None or r < lrc_pick[0] or (r == lrc_pick[0] == 0 and heard > lrc_pick[3]):
                lrc_pick = (r, best, lines, heard)
        if rejected:
            print(
                f"[Lyrics] {video_id}: LRCLIB lyrics not sung in this video, skipped: {rejected}",
                flush=True,
            )
        if lrc_pick and lrc_pick[0] == 0:
            return await _lrclib_result(lrc_pick[1], lrc_pick[2])

    # 4. Lyrics the official channel wrote in the video description, timed by listening.
    # The label's own text, heard being sung: better than a search hit nobody confirmed.
    desc = (
        await _lyrics_from_official_description(video_id, info)
        if script != "latin" and "description" not in bad
        else None
    )
    if desc:
        lines, ctc_info = desc
        return {
            "video_id": video_id,
            "has_subtitles": True,
            "language": "th",
            "source": "description",
            "source_key": "description",
            "duration_match": "exact",
            "auto_offset_ms": 0,
            "lrc_track": f"คำอธิบายคลิป — {info.get('channel') or info.get('uploader') or ''}",
            "available_languages": available,
            "pronunciation_aligned": ctc_info,
            "lines": lines,
        }
    if lrc_pick:
        return await _lrclib_result(lrc_pick[1], lrc_pick[2])

    # 4.5 LRCLIB plainLyrics (untimed clean lyrics, timed automatically via CTC / Whisper)
    if title:
        plain_candidates: list[dict[str, Any]] = []
        credit = _youtube_song_query(info)
        plain_queries = (
            [(credit[0], credit[1] or channel_hint)] if credit else []
        ) + [(title, channel_hint)]
        seen_plain_ids: set[int] = set()
        for pq, pa_hint in plain_queries:
            try:
                hits = await search_lrclib(
                    pq,
                    target_duration=yt_duration or None,
                    target_artist=pa_hint,
                    script=script,
                    include_plain=True,
                )
            except Exception:
                continue
            for c in hits:
                cid = int(c.get("id") or 0)
                if (
                    cid not in seen_plain_ids
                    and c.get("is_plain")
                    and c.get("plain_lyrics")
                    and f"lrclib_plain:{cid}" not in bad
                ):
                    seen_plain_ids.add(cid)
                    plain_candidates.append(c)
        from app import lyric_align_service as la

        emissions = (
            await asyncio.to_thread(la.load_emissions, video_id) if la.is_available() else None
        )
        for best in plain_candidates[:3]:
            lines = parse_plain_lyrics(best["plain_lyrics"], yt_duration_ms)
            if len(lines) < 4:
                continue
            status = "unverified"
            if emissions is not None:
                _res, status = await asyncio.to_thread(
                    la.align_for_video, video_id, lines, emissions
                )
                if status == "no_match":
                    continue
            if status in ("not_thai", "unverified") and not _lrc_artist_confirmed(best, info):
                continue
            return {
                "video_id": video_id,
                "has_subtitles": True,
                "language": "lrc",
                "source": "lrclib_plain",
                "source_key": f"lrclib_plain:{best.get('id')}",
                "duration_match": best.get("duration_match") or "unknown",
                "auto_offset_ms": 0,
                "lrc_track": f"{best['track_name']} — {best['artist_name']} (จับเวลาอัตโนมัติ)",
                "available_languages": available,
                "lines": lines,
            }

    # 5. Fallback: YouTube Automatic Captions (ASR)
    auto_pick = _pick_subtitle_track(info, lang, allow_auto=True)
    if script == "latin" and not (auto_pick and _lang_base(auto_pick[0]) == "en"):
        en_key = _match_lang(info.get("automatic_captions") or {}, "en")
        auto_pick = (en_key, "auto", info["automatic_captions"][en_key]) if en_key else None
    if auto_pick and f"youtube_auto:{auto_pick[0]}" in bad:
        auto_pick = None
    if auto_pick:
        picked_lang, _src, fmts = auto_pick
        lines = await _yt_track_lines(video_id, info, auto_pick)
        if not _lines_in_script(lines, script):
            lines = []
        return {
            "video_id": video_id,
            "has_subtitles": len(lines) > 0,
            "language": picked_lang,
            "source": "youtube_auto",
            "source_key": f"youtube_auto:{picked_lang}",
            "duration_match": "exact",
            "auto_offset_ms": 0,
            "lrc_track": None,
            "available_languages": available,
            "lines": lines,
        }

    # 6. Fallback: Whisper vocal transcription (when no external lyrics exist)
    from app import lyric_align_service as la
    from app import whisper_align_service as wa

    if wa.is_available() and "whisper_asr" not in bad:
        w_segs = await asyncio.to_thread(wa.load_transcript, video_id)
        if w_segs is None:
            if _ai_stems_ready(video_id) and _alignment_requester:
                _alignment_requester(video_id)
        else:
            w_lines = wa.whisper_only_lines(w_segs)
            if len(w_lines) >= 3:
                return {
                    "video_id": video_id,
                    "has_subtitles": True,
                    "language": la.language_of(video_id),
                    "source": "whisper_asr",
                    "source_key": "whisper_asr",
                    "duration_match": "exact",
                    "auto_offset_ms": 0,
                    "lrc_track": "ถอดเสียงจากคลิป (AI Whisper)",
                    "available_languages": available,
                    "lines": w_lines,
                }

    return {
        "video_id": video_id,
        "has_subtitles": False,
        "language": None,
        "source": None,
        "duration_match": None,
        "auto_offset_ms": 0,
        "lrc_track": None,
        "available_languages": available,
        "lines": [],
    }

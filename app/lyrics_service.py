"""Synced LRC lyrics lookup (LRCLIB), parsing, and auto-offset alignment."""

from __future__ import annotations

import re
from typing import Any

import httpx

_NOISE_PATTERNS = (
    r"\[.*?\]",
    r"\(.*?(official|mv|music video|lyric|lyrics|audio|karaoke|คาราโอเกะ|ver\.|version|live|hd|4k).*?\)",
    r"【.*?】",
    r"\b(official\s*(music\s*)?(video|mv|audio|lyric\s*video)|lyric\s*video|lyrics|karaoke|คาราโอเกะ|4k|hd)\b",
)

_LRC_TIME_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_WORD_TIME_RE = re.compile(r"<(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?>")
_SKIP_VOCAL_RE = re.compile(r"^[\s\[(\♪♫🎵🎶\-\.]+(?:music|เพลง|ดนตรี|applause)?[\s\])\♪♫🎵🎶\-\.]*$", re.I)


def clean_song_title(raw_title: str) -> str:
    """Strip YouTube noise tags from a video title to improve LRC search matching."""
    cleaned = raw_title
    for pat in _NOISE_PATTERNS:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
    # Remove trailing pipe/dash channel suffixes like " | GMM Grammy"
    cleaned = re.sub(r"\s*\|\s*.*$", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—|")
    return cleaned or raw_title.strip()


def _ts_to_ms(minutes: str, seconds: str, frac: str | None) -> int:
    m = int(minutes)
    s = int(seconds)
    ms = 0
    if frac:
        if len(frac) == 1:
            ms = int(frac) * 100
        elif len(frac) == 2:
            ms = int(frac) * 10
        else:
            ms = int(frac[:3])
    return (m * 60 + s) * 1000 + ms


def parse_lrc(lrc_text: str, total_duration_ms: int | None = None) -> list[dict[str, Any]]:
    """Parse standard and enhanced LRC text into karaoke lines."""
    entries: list[dict[str, Any]] = []

    for raw_line in lrc_text.splitlines():
        matches = list(_LRC_TIME_RE.finditer(raw_line))
        if not matches:
            continue
        lyric_body = _LRC_TIME_RE.sub("", raw_line).strip()
        if not lyric_body:
            continue

        # Check for enhanced LRC word timestamps <mm:ss.xx>
        word_matches = list(_WORD_TIME_RE.finditer(lyric_body))
        plain_text = _WORD_TIME_RE.sub("", lyric_body)
        plain_text = re.sub(r"\s+", " ", plain_text).strip()
        if not plain_text:
            continue

        for m in matches:
            start_ms = _ts_to_ms(m.group(1), m.group(2), m.group(3))
            words: list[dict[str, Any]] = []
            if word_matches:
                # Extract word segments with inline timestamps
                parts = _WORD_TIME_RE.split(lyric_body)
                # parts layout: [prefix, min, sec, frac, text, min, sec, frac, text, ...]
                i = 1
                while i + 3 < len(parts):
                    w_start = _ts_to_ms(parts[i], parts[i + 1], parts[i + 2])
                    w_text = parts[i + 3]
                    if w_text.strip():
                        words.append({"start_ms": w_start, "end_ms": w_start + 350, "text": w_text})
                    i += 4
                for idx in range(len(words) - 1):
                    words[idx]["end_ms"] = max(words[idx]["start_ms"] + 80, words[idx + 1]["start_ms"])

            entries.append(
                {
                    "start_ms": start_ms,
                    "end_ms": start_ms + 4000,
                    "text": plain_text,
                    "words": words,
                }
            )

    entries.sort(key=lambda x: x["start_ms"])

    for i in range(len(entries)):
        if i + 1 < len(entries):
            nxt = entries[i + 1]["start_ms"]
            entries[i]["end_ms"] = max(entries[i]["start_ms"] + 300, min(nxt, entries[i]["start_ms"] + 12000))
        else:
            fallback_end = entries[i]["start_ms"] + 6000
            if total_duration_ms and total_duration_ms > entries[i]["start_ms"]:
                fallback_end = min(total_duration_ms, entries[i]["start_ms"] + 8000)
            entries[i]["end_ms"] = fallback_end

        if entries[i]["words"]:
            entries[i]["words"][-1]["end_ms"] = max(
                entries[i]["words"][-1]["start_ms"] + 120,
                entries[i]["end_ms"],
            )

    return entries


def _classify_duration_match(lrc_dur: int | None, target_dur: int | None) -> tuple[str, int | None]:
    if not lrc_dur or not target_dur or target_dur <= 0:
        return "unknown", None
    diff = abs(int(lrc_dur) - int(target_dur))
    if diff <= 3:
        return "exact", diff
    if diff <= 10:
        return "close", diff
    return "mismatch", diff


async def _query_lrclib(q: str, client: httpx.AsyncClient) -> list[dict[str, Any]]:
    resp = await client.get("https://lrclib.net/api/search", params={"q": q})
    if resp.status_code != 200:
        return []
    data = resp.json()
    return data if isinstance(data, list) else []


async def search_lrclib(query: str, target_duration: int | None = None) -> list[dict[str, Any]]:
    """Search LRCLIB for synced LRC lyrics and rank by duration proximity."""
    clean_q = clean_song_title(query)
    if not clean_q:
        return []

    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        raw_items = await _query_lrclib(clean_q, client)
        # Fallback: if "Artist - Title" returned nothing, try without dash or each side
        if not raw_items and re.search(r"\s[-–—]\s", clean_q):
            parts = [p.strip() for p in re.split(r"\s[-–—]\s", clean_q) if p.strip()]
            for candidate_q in [" ".join(parts), *parts]:
                raw_items = await _query_lrclib(candidate_q, client)
                if raw_items:
                    break

    candidates: list[dict[str, Any]] = []
    for item in raw_items:
        synced = item.get("syncedLyrics")
        if not synced:
            continue
        dur = int(item.get("duration") or 0)
        match_kind, dur_diff = _classify_duration_match(dur, target_duration)
        candidates.append(
            {
                "id": int(item["id"]),
                "track_name": item.get("trackName") or "",
                "artist_name": item.get("artistName") or "",
                "duration": dur,
                "duration_match": match_kind,
                "duration_diff": dur_diff,
                "synced_lyrics": synced,
            }
        )

    candidates.sort(
        key=lambda c: (
            c["duration_diff"] if c["duration_diff"] is not None else 9999,
            c["id"],
        )
    )
    return candidates[:8]


async def get_lrclib_by_id(lrc_id: int) -> dict[str, Any] | None:
    """Fetch a specific LRCLIB record by ID."""
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        resp = await client.get(f"https://lrclib.net/api/get/{int(lrc_id)}")
        if resp.status_code != 200:
            return None
        item = resp.json()
    synced = item.get("syncedLyrics")
    if not synced:
        return None
    return {
        "id": int(item["id"]),
        "track_name": item.get("trackName") or "",
        "artist_name": item.get("artistName") or "",
        "duration": int(item.get("duration") or 0),
        "synced_lyrics": synced,
    }


def compute_auto_offset_ms(
    lrc_lines: list[dict[str, Any]],
    yt_lines: list[dict[str, Any]],
    yt_duration: int,
    lrc_duration: int | None,
) -> int:
    """Estimate initial offset_ms when YouTube MV has an intro compared to studio LRC."""
    if not lrc_lines:
        return 0
    if lrc_duration and yt_duration and abs(yt_duration - lrc_duration) <= 3:
        return 0

    first_yt_ms: int | None = None
    for ln in yt_lines:
        txt = (ln.get("text") or "").strip()
        if txt and not _SKIP_VOCAL_RE.match(txt):
            first_yt_ms = int(ln["start_ms"])
            break

    if first_yt_ms is None:
        return 0

    first_lrc_ms = int(lrc_lines[0]["start_ms"])
    diff = first_yt_ms - first_lrc_ms
    # Apply only if within realistic MV intro/outro range (-15s to +45s)
    if -15000 <= diff <= 45000:
        return diff
    return 0

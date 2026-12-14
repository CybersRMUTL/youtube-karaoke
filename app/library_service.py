"""Songs this room has played, kept with their title and details so the ones still in
the download cache can be played again at once (Control > "เคยเล่น").

Stored in .cache/library.json: video_id -> song fields plus "last_played" (epoch s).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

FIELDS = ("title", "channel", "duration", "duration_text", "thumbnail", "is_karaoke")
MAX_SONGS = 3000  # songs remembered; the oldest played are forgotten past this


class Library:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._songs: dict[str, dict[str, Any]] | None = None

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._songs is None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self._songs = {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}
            except (OSError, ValueError):
                self._songs = {}
        return self._songs

    def _save(self) -> None:
        songs = self._load()
        if len(songs) > MAX_SONGS:
            keep = sorted(songs.items(), key=lambda kv: kv[1].get("last_played") or 0, reverse=True)
            self._songs = songs = dict(keep[:MAX_SONGS])
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(songs, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[Library] could not save: {exc}", flush=True)

    def record(self, song: dict[str, Any], played: bool = False) -> None:
        """Remember a song's details (from the queue); played=True when it starts on stage."""
        vid = str(song.get("video_id") or "")
        if not vid:
            return
        with self._lock:
            songs = self._load()
            entry = dict(songs.get(vid) or {})
            for f in FIELDS:
                value = song.get(f)
                if value not in (None, "") and not (f == "title" and value == "Untitled"):
                    entry[f] = value
            if played:
                entry["last_played"] = time.time()
                entry["plays"] = int(entry.get("plays") or 0) + 1
            if entry == songs.get(vid):
                return
            songs[vid] = entry
            self._save()

    def get(self, video_id: str) -> dict[str, Any] | None:
        with self._lock:
            e = self._load().get(video_id)
            return dict(e) if e else None

    def cached_songs(self, is_cached: Callable[[str], bool]) -> list[dict[str, Any]]:
        """Played songs still in the download cache, last played first."""
        with self._lock:
            songs = dict(self._load())
        out = [
            {
                "video_id": vid,
                **{f: e.get(f) for f in FIELDS},
                "last_played": e.get("last_played") or 0,
                "plays": int(e.get("plays") or 0),
            }
            for vid, e in songs.items()
            if e.get("title") and e.get("last_played") and is_cached(vid)
        ]
        out.sort(key=lambda s: s["last_played"], reverse=True)
        for s in out:
            s["thumbnail"] = s["thumbnail"] or f"https://i.ytimg.com/vi/{s['video_id']}/hqdefault.jpg"
            s["is_karaoke"] = bool(s["is_karaoke"])
        return out

    def search(self, query: str, is_cached: Callable[[str], bool], mode: str = "auto", limit: int = 12) -> list[dict[str, Any]]:
        """Downloaded songs whose title or channel has every word of query (case, spaces
        and punctuation ignored, so Thai typed without spaces matches too): searched on
        this machine, without asking YouTube. Karaoke clips first in "auto"."""
        words = [_fold(w) for w in query.split()]
        words = [w for w in words if w]
        if not words:
            return []
        hits = []
        for s in self.cached_songs(is_cached):
            if mode == "karaoke" and not s["is_karaoke"] or mode == "original" and s["is_karaoke"]:
                continue
            text = _fold(f"{s.get('title') or ''} {s.get('channel') or ''}")
            if all(w in text for w in words):
                hits.append(s)
        hits.sort(key=lambda s: (not s["is_karaoke"], -(s["plays"] or 0)))  # stable: recent first
        return hits[:limit]


_NOT_WORD = re.compile(r"[\W_]+", re.UNICODE)


def _fold(text: str) -> str:
    """Lowercase, without spaces or punctuation (Thai vowel marks are kept)."""
    return _NOT_WORD.sub("", text.casefold())

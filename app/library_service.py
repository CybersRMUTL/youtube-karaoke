"""Songs this room has played, kept with their title and details so the ones still in
the download cache can be played again at once (Control > "เคยเล่น").

Stored in .cache/library.json: video_id -> song fields plus "last_played" (epoch s).
"""

from __future__ import annotations

import json
import os
import unicodedata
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
        """Downloaded songs matching query, searched on this machine without asking YouTube.

        Forgiving, as people type at a party: case, spaces and punctuation don't matter
        (Thai typed without spaces, or with a space in the wrong place, still matches),
        nor do Thai tone marks, and a word may be mistyped (one letter wrong in 4-7
        letters, two in longer ones). Exact matches come first, then the closest; karaoke
        clips first among equals in "auto"."""
        words = [w for w in (_fold(w) for w in query.split()) if w]
        if not words:
            return []
        whole = "".join(words)  # the query with its spaces taken out
        scored: list[tuple[tuple[int, int], dict[str, Any]]] = []
        for s in self.cached_songs(is_cached):
            if mode == "karaoke" and not s["is_karaoke"] or mode == "original" and s["is_karaoke"]:
                continue
            score = _match(words, whole, _fold(f"{s.get('title') or ''} {s.get('channel') or ''}"))
            if score is not None:
                scored.append((score, s))
        scored.sort(key=lambda x: (x[0], not x[1]["is_karaoke"], -(x[1]["plays"] or 0)))  # stable: recent first
        return [s for _score, s in scored[:limit]]


# Thai tone marks, mai taikhu and thanthakhat: often mistyped or left out.
_TONE_MARKS = dict.fromkeys(map(ord, "\u0e47\u0e48\u0e49\u0e4a\u0e4b\u0e4c"))


def _fold(text: str) -> str:
    """Lowercase, letters, marks and digits only: no spaces or punctuation. Thai vowel
    and tone marks are kept (they are combining marks, which \\w alone would drop)."""
    return "".join(c for c in unicodedata.normalize("NFC", text.casefold()) if unicodedata.category(c)[0] in "LMN")


def _allowed_typos(word: str) -> int:
    n = len(word)
    return 0 if n < 4 else 1 if n < 8 else 2


def _typos_in(word: str, text: str) -> int:
    """Fewest letters changed, added or left out for word to appear somewhere in text
    (edit distance to the closest part of text)."""
    prev = [0] * (len(text) + 1)  # a match may start anywhere in text
    for i, wc in enumerate(word, 1):
        cur = [i] + [0] * len(text)
        for j, tc in enumerate(text, 1):
            cur[j] = min(prev[j - 1] + (wc != tc), prev[j] + 1, cur[j - 1] + 1)
        prev = cur
    return min(prev)


def _match(words: list[str], whole: str, text: str) -> tuple[int, int] | None:
    """(tier, typos) for a song's folded title and channel, lower is better; None when
    it doesn't match. Tiers: 0 every word as typed; 1 the same, tone marks aside; 2 with
    typos (the query's spaces may be anywhere: its words are also tried run together)."""
    if all(w in text for w in words):
        return (0, 0)
    loose_text = text.translate(_TONE_MARKS)
    loose_words = [w.translate(_TONE_MARKS) for w in words]
    loose_words = [w for w in loose_words if w] or loose_words
    if all(w in loose_text for w in loose_words):
        return (1, 0)
    best: int | None = None
    for parts in (loose_words, [whole.translate(_TONE_MARKS)]):
        total = 0
        for w in parts:
            typos = _typos_in(w, loose_text) if w not in loose_text else 0
            if typos > _allowed_typos(w):
                break
            total += typos
        else:
            best = total if best is None else min(best, total)
    return None if best is None else (2, best)

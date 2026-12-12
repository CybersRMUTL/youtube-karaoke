"""Persistent JSON-backed playlist storage for the Karaoke system."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PLAYLIST_PATH = BASE_DIR / ".cache" / "playlists.json"


def _get_storage_path() -> Path:
    env_path = os.environ.get("KARAOKE_PLAYLIST_FILE", "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_PLAYLIST_PATH


class PlaylistService:
    """Manages persistent named playlists stored as JSON on disk."""

    def __init__(self, storage_path: Path | None = None) -> None:
        self._storage_path = storage_path
        self._lock = asyncio.Lock()

    @property
    def storage_path(self) -> Path:
        return self._storage_path or _get_storage_path()

    def _read_all_sync(self) -> list[dict[str, Any]]:
        path = self.storage_path
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if isinstance(raw, dict) and isinstance(raw.get("playlists"), list):
            return list(raw["playlists"])
        if isinstance(raw, list):
            return list(raw)
        return []

    def _write_all_sync(self, playlists: list[dict[str, Any]]) -> None:
        path = self.storage_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(".tmp")
        payload = {"version": 1, "playlists": playlists}
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, path)

    @staticmethod
    def _normalize_song(song: dict[str, Any]) -> dict[str, Any]:
        return {
            "item_id": song.get("item_id") or uuid.uuid4().hex[:10],
            "video_id": str(song["video_id"]),
            "title": str(song.get("title") or "Untitled").strip()[:200] or "Untitled",
            "channel": str(song.get("channel") or "YouTube").strip()[:120] or "YouTube",
            "duration": int(song.get("duration") or 0),
            "duration_text": str(song.get("duration_text") or "--:--")[:20],
            "thumbnail": str(song.get("thumbnail") or "")[:500],
            "is_karaoke": bool(song.get("is_karaoke", False)),
        }

    async def list_playlists(self) -> list[dict[str, Any]]:
        async with self._lock:
            return self._read_all_sync()

    async def get_playlist(self, playlist_id: str) -> dict[str, Any] | None:
        async with self._lock:
            playlists = self._read_all_sync()
            return next((p for p in playlists if p.get("playlist_id") == playlist_id), None)

    async def create_playlist(
        self, name: str, songs: list[dict[str, Any]] | None = None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        clean_name = name.strip()[:80]
        if not clean_name:
            raise ValueError("Playlist name cannot be empty")
        now = time.time()
        seen_ids: set[str] = set()
        normalized_songs: list[dict[str, Any]] = []
        for s in songs or []:
            vid = str(s.get("video_id") or "")
            if not vid or vid in seen_ids:
                continue
            seen_ids.add(vid)
            normalized_songs.append(self._normalize_song(s))

        playlist: dict[str, Any] = {
            "playlist_id": uuid.uuid4().hex[:10],
            "name": clean_name,
            "created_at": now,
            "updated_at": now,
            "songs": normalized_songs,
        }
        async with self._lock:
            playlists = self._read_all_sync()
            playlists.insert(0, playlist)
            self._write_all_sync(playlists)
            return playlist, playlists

    async def rename_playlist(self, playlist_id: str, name: str) -> list[dict[str, Any]] | None:
        clean_name = name.strip()[:80]
        if not clean_name:
            raise ValueError("Playlist name cannot be empty")
        async with self._lock:
            playlists = self._read_all_sync()
            target = next((p for p in playlists if p.get("playlist_id") == playlist_id), None)
            if target is None:
                return None
            target["name"] = clean_name
            target["updated_at"] = time.time()
            self._write_all_sync(playlists)
            return playlists

    async def delete_playlist(self, playlist_id: str) -> tuple[bool, list[dict[str, Any]]]:
        async with self._lock:
            playlists = self._read_all_sync()
            filtered = [p for p in playlists if p.get("playlist_id") != playlist_id]
            if len(filtered) == len(playlists):
                return False, playlists
            self._write_all_sync(filtered)
            return True, filtered

    async def add_song(
        self, playlist_id: str, song: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, bool, list[dict[str, Any]]]:
        """Add a song to a playlist. Returns (playlist, added_new, all_playlists)."""
        async with self._lock:
            playlists = self._read_all_sync()
            target = next((p for p in playlists if p.get("playlist_id") == playlist_id), None)
            if target is None:
                return None, False, playlists
            songs = target.setdefault("songs", [])
            vid = str(song["video_id"])
            if any(s.get("video_id") == vid for s in songs):
                return target, False, playlists
            songs.append(self._normalize_song(song))
            target["updated_at"] = time.time()
            self._write_all_sync(playlists)
            return target, True, playlists

    async def remove_song(
        self, playlist_id: str, item_id: str
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        async with self._lock:
            playlists = self._read_all_sync()
            target = next((p for p in playlists if p.get("playlist_id") == playlist_id), None)
            if target is None:
                return None, playlists
            songs = target.get("songs", [])
            target["songs"] = [s for s in songs if s.get("item_id") != item_id]
            target["updated_at"] = time.time()
            self._write_all_sync(playlists)
            return target, playlists

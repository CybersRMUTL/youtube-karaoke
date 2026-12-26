"""Room state and WebSocket broadcast manager for the Karaoke system."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import WebSocket

from app.youtube_service import (
    get_foreign_lyrics_mode,
    get_picture_upgrades,
    get_picture_sharpen,
    get_playlist_prefetch,
    get_video_height,
    read_settings,
    save_setting,
)

# How Stage moves from one lyric line to the next: "alternate" (two rows sung in turn,
# like a karaoke machine), "slide" (the next line glides up), "instant" (the old swap).
LINE_STYLES = ("alternate", "slide", "instant")
# How the lyrics look on the Stage: "band" (the sung line big over a band, the next one
# small) or "classic" (two rows the same size, centred, outlined text
# whose colour changes as it is sung, dots counting in, as karaoke machines show them).
LYRIC_LOOKS = ("band", "classic")
# Lyric text size on the Stage, times the first size (1.0), in steps of 0.1 (Control's
# −/+). 2.0 is the default: the line being sung about 8% of the screen's height, as big
# as karaoke screens show it.
FONT_SCALE_MIN = 1.0
FONT_SCALE_MAX = 3.0
DEFAULT_FONT_SCALE = 2.0
# The band behind the lyrics on the Stage: its colour and how solid it is (0: clear, 100:
# solid). The defaults are the band as it always was.
DEFAULT_BAND_COLOR = "#121216"
DEFAULT_BAND_OPACITY = 86

# Guest reactions (they float up the Stage screen) and when stars can be given.
REACTIONS = ("👏", "❤️", "🔥", "😂", "🎉")
RATING_OPEN_LAST_S = 60


EQ_PRESETS = ("flat", "karaoke", "bass", "edm", "clear", "warm", "punch", "custom")
EQ_PROFILES_MAX = 12
EQ_PROFILE_NAME_MAX = 24


def _clean_bands(bands: Any) -> list[float] | None:
    try:
        if len(bands) != 5:
            return None
        return [max(-12.0, min(12.0, round(float(b), 1))) for b in bands]
    except (TypeError, ValueError):
        return None


def _saved_eq_profiles() -> list[dict[str, Any]]:
    """EQ settings saved under a name in Control, kept in settings.json."""
    out: list[dict[str, Any]] = []
    for p in read_settings().get("eq_profiles") or []:
        if not isinstance(p, dict):
            continue
        bands = _clean_bands(p.get("bands"))
        name = str(p.get("name") or "").strip()[:EQ_PROFILE_NAME_MAX]
        pid = str(p.get("id") or "")
        if bands and name and pid.isalnum():
            out.append({"id": pid, "name": name, "bands": bands})
    return out[:EQ_PROFILES_MAX]


def _saved_eq() -> tuple[str, list[float]] | None:
    """The EQ in use when the server last stopped."""
    eq = read_settings().get("eq")
    if not isinstance(eq, dict):
        return None
    bands = _clean_bands(eq.get("bands"))
    preset = eq.get("preset")
    if not bands or not isinstance(preset, str):
        return None
    return preset, bands


def _clean_band_color(value: Any) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return value.lower()
    return None


def _clean_band_opacity(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, min(100, int(round(value))))


def _saved_band() -> tuple[str, int]:
    saved = read_settings()
    color = _clean_band_color(saved.get("lyric_band_color")) or DEFAULT_BAND_COLOR
    opacity = _clean_band_opacity(saved.get("lyric_band_opacity"))
    return color, DEFAULT_BAND_OPACITY if opacity is None else opacity


def _clean_font_scale(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(max(FONT_SCALE_MIN, min(FONT_SCALE_MAX, float(value))), 1)


def _saved_font_scale() -> float:
    scale = _clean_font_scale(read_settings().get("lyric_font_scale"))
    return DEFAULT_FONT_SCALE if scale is None else scale


def _saved_look() -> str:
    look = read_settings().get("lyric_look")
    return look if look in LYRIC_LOOKS else "band"


def _saved_line_style() -> str:
    style = read_settings().get("lyric_line_style")
    return style if style in LINE_STYLES else "alternate"


# How far ahead of the voice the Stage shows lyrics and the highlight, for the whole
# room: it depends on the screen and speakers more than on the song.
LYRIC_LEAD_DEFAULT_MS = 500
LYRIC_LEAD_MIN_MS = 0
LYRIC_LEAD_MAX_MS = 1500


def _clean_lead_ms(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(LYRIC_LEAD_MIN_MS, min(LYRIC_LEAD_MAX_MS, int(round(value))))


def _saved_lead_ms() -> int:
    lead = _clean_lead_ms(read_settings().get("lyric_lead_ms"))
    return LYRIC_LEAD_DEFAULT_MS if lead is None else lead


class KaraokeStateManager:
    """Manages playback, queue, audio FX, and subtitle sync state across clients."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._clients: set[WebSocket] = set()
        self._stages: list[WebSocket] = []
        self._master_stage: WebSocket | None = None
        # Which Stage screens are full screen now (each one says so itself).
        self._stage_fullscreen: dict[WebSocket, str] = {}  # "full", or "tap": waiting for one
        self._position_updated_at: float = time.monotonic()
        self.current_song: dict[str, Any] | None = None
        self.queue: list[dict[str, Any]] = []
        self.playback: dict[str, Any] = {
            "is_playing": False,
            "position": 0.0,
            "duration": 0.0,
            "volume": 1.0,
            "seek_to": None,
            "seek_nonce": 0,
        }
        self.audio_fx: dict[str, Any] = {
            "vocal_cut": False,
            "vocal_cut_strength": 1.0,
            # Guide vocal: keep the singer as a soft chorus over the AI instrumental.
            "guide_vocal": False,
            "guide_vocal_level": 0.5,
            "pitch_semitones": 0,
            "eq_preset": "flat",  # the enhancer already tunes each song; EQ is for taste and the room
            "eq_bands": [0.0, 0.0, 0.0, 0.0, 0.0],
            "audio_enhance": True,
            # Every song at the same loudness, and the AI music at the song's (see
            # loudness_service); kept in settings.json.
            "loudness_match": read_settings().get("loudness_match", True) is not False,
            "sfx_volume": 1.0,
        }
        self.eq_profiles: list[dict[str, Any]] = _saved_eq_profiles()
        saved_eq = _saved_eq()
        if saved_eq:
            preset, bands = saved_eq
            known = preset in EQ_PRESETS or any(f"profile:{p['id']}" == preset for p in self.eq_profiles)
            self.audio_fx["eq_preset"] = preset if known else "custom"
            self.audio_fx["eq_bands"] = bands
        self.lyrics: dict[str, Any] = {
            "mode": "auto",  # "auto" | "always" | "off"
            "duet_colors": True,  # duet lines coloured by who sings them
            "look": _saved_look(),  # LYRIC_LOOKS; kept in settings.json
            "line_style": _saved_line_style(),  # LINE_STYLES; kept in settings.json
            "font_scale": _saved_font_scale(),  # 1.0 .. 3.0; kept in settings.json
            "band_color": _saved_band()[0],  # the band behind the lyrics; kept in settings.json
            "band_opacity": _saved_band()[1],  # 0 clear .. 100 solid
            "lead_ms": _saved_lead_ms(),  # lyrics run this far ahead of the voice; kept in settings.json
            "lang": None,
            "offset_ms": 0,
            "lrc_id": None,
        }
        self.guest_requests_enabled: bool = True
        self.auto_score_enabled: bool = True
        # Guests send reactions during a song and stars near its end (Control can turn
        # this off). Kept for the song on stage only.
        self.guest_feedback_enabled: bool = True
        self._feedback_queue_id: str | None = None
        self._votes: dict[str, int] = {}  # guest device -> stars 1-5
        self._reaction_counts: dict[str, int] = {}
        self._rating_announced: tuple[str, bool] | None = None  # (queue_id, open) last told
        self.listen_mode: bool = False
        # Listen mode plays the queue in a random order (only while listen mode is on).
        self.listen_shuffle: bool = False
        # Listen mode keeps every song: one that played goes to the end of the queue
        # (marked "played" this round), and none comes again before all the others played.
        self.listen_loop: bool = False
        # video_id -> "synced" | "lrc" | "yt" | "auto" | "none": what subtitles a song has.
        self.subtitle_status: dict[str, str] = {}
        # video_id -> what is being done to get it ready (main._prep_step), for the queue.
        self.prep_status: dict[str, dict[str, Any]] = {}
        # YouTube is refusing us (youtube_gate.notice) and the account state, for
        # Control's pop-up; None while YouTube lets us through.
        self.youtube_notice: dict[str, Any] | None = None
        # video_id -> "lrc" | "none" from the quick search-result check: shown until the
        # full check (subtitle_status) has an answer, so an added song doesn't go blank.
        self.subtitle_hint: dict[str, str] = {}
        self.build_id: str | None = None
        self._saved_karaoke_fx: dict[str, Any] | None = None
        self._last_auto_scored_queue_id: str | None = None
        # Where the queue is kept on disk (set by restore_room); None: not kept.
        self._room_path: Path | None = None
        self._room_saved: tuple[str, float] | None = None  # (queue json, position) last written

    # --- The queue survives a restart ----------------------------------------------------

    def restore_room(self, path: Path) -> int:
        """Load the queue kept in `path`, and keep it there from now on. The song that was
        on stage goes back to the top of the queue: the stage starts empty, since no Stage
        page is open yet to play it. Returns how many songs came back."""
        self._room_path = path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        if not isinstance(data, dict):
            return 0

        def clean(item: Any) -> dict[str, Any] | None:
            if not isinstance(item, dict) or not isinstance(item.get("video_id"), str):
                return None
            out = self._make_queue_item(item)
            qid = item.get("queue_id")
            if isinstance(qid, str) and qid.isalnum() and len(qid) <= 32:
                out["queue_id"] = qid
            return out

        self.queue = [q for q in (clean(i) for i in data.get("queue") or []) if q]
        on_stage = clean(data.get("current_song"))
        if on_stage is not None:
            self.queue.insert(0, on_stage)
        self.current_song = None
        self._room_saved = (self._room_json(), self.current_playhead()[1])
        return len(self.queue) + (1 if self.current_song else 0)

    def _room_json(self) -> str:
        return json.dumps({"queue": self.queue, "current_song": self.current_song}, ensure_ascii=False)

    def save_room(self, force: bool = False) -> None:
        """Write the queue to disk when it changed (or the playhead moved 5 s or more)."""
        if self._room_path is None:
            return
        room = self._room_json()
        _vid, pos = self.current_playhead()
        if not force and self._room_saved is not None:
            same_room, saved_pos = self._room_saved
            if same_room == room and abs(pos - saved_pos) < 5:
                return
        data = {"version": 1, "saved_at": int(time.time()), "position": round(pos, 1),
                **json.loads(room)}
        tmp = self._room_path.with_suffix(".tmp")
        try:
            self._room_path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._room_path)
            self._room_saved = (room, pos)
        except OSError as exc:
            print(f"[Queue] saving the queue failed: {exc}", flush=True)

    def current_playhead(self) -> tuple[str | None, float]:
        """Return (video_id on stage, live playback position in seconds)."""
        if self.current_song is None:
            return None, 0.0
        pos = float(self.playback.get("position") or 0.0)
        if self.playback.get("is_playing"):
            pos += max(0.0, time.monotonic() - self._position_updated_at)
        return self.current_song["video_id"], pos

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of the full room state."""
        pb = dict(self.playback)
        if pb.get("is_playing") and self.current_song is not None:
            elapsed = max(0.0, time.monotonic() - self._position_updated_at)
            live_pos = pb["position"] + elapsed
            if pb.get("duration") and pb["duration"] > 0:
                live_pos = min(pb["duration"], live_pos)
            pb["position"] = live_pos
        return {
            "type": "state",
            "build": self.build_id,
            "current_song": self.current_song,
            "queue": list(self.queue),
            "playback": pb,
            "audio_fx": dict(self.audio_fx),
            "lyrics": dict(self.lyrics),
            "eq_profiles": [dict(p) for p in self.eq_profiles],
            "guest_requests_enabled": self.guest_requests_enabled,
            "auto_score_enabled": self.auto_score_enabled,
            "guest_feedback": self._feedback_snapshot(),
            "foreign_lyrics": get_foreign_lyrics_mode(),
            "video_height": get_video_height(),
            "picture_upgrades": get_picture_upgrades(),
            "playlist_prefetch": get_playlist_prefetch(),
            "picture_sharpen": get_picture_sharpen(),
            "listen_mode": self.listen_mode,
            "listen_shuffle": self.listen_shuffle,
            "listen_loop": self.listen_loop,
            "stage_screens": self._stage_screens(),
            "subtitle_status": self._subtitle_status_for_room(),
            "prep_status": {v: p for v, p in self.prep_status.items() if v in set(self.room_video_ids())},
            "youtube_notice": self.youtube_notice,
        }

    def room_video_ids(self) -> list[str]:
        ids = [s["video_id"] for s in self.queue]
        if self.current_song is not None:
            ids.insert(0, self.current_song["video_id"])
        return list(dict.fromkeys(ids))

    def _subtitle_status_for_room(self) -> dict[str, str]:
        out = {}
        for v in self.room_video_ids():
            kind = self.subtitle_status.get(v) or self.subtitle_hint.get(v)
            if kind:
                out[v] = kind
        return out

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        await ws.send_json(self.snapshot())

    def _stage_screens(self) -> dict[str, int]:
        live = [ws for ws in self._stages if ws in self._clients]
        screens = [self._stage_fullscreen.get(ws, "") for ws in live]
        return {"count": len(live), "fullscreen": screens.count("full"), "waiting_tap": screens.count("tap")}

    async def set_stage_fullscreen(self, ws: WebSocket, fullscreen: bool, waiting_tap: bool = False) -> None:
        """A Stage screen went in or out of full screen, or is waiting for a tap on it to
        go full screen (a browser allows full screen only after one): Control shows it."""
        screen = "full" if fullscreen else "tap" if waiting_tap else ""
        if ws not in self._stages or self._stage_fullscreen.get(ws, "") == screen:
            return
        self._stage_fullscreen[ws] = screen
        await self.broadcast()

    async def register_stage(self, ws: WebSocket) -> bool:
        """Register a Stage screen and elect a single Master Clock Stage."""
        if ws not in self._stages:
            self._stages.append(ws)
        if self._master_stage is None or self._master_stage not in self._clients:
            self._master_stage = ws
        is_master = self._master_stage is ws
        await ws.send_json({"type": "stage_role", "is_master": is_master})
        await self.broadcast()  # Control shows how many Stage screens there are
        return is_master

    async def disconnect_async(self, ws: WebSocket) -> None:
        self._clients.discard(ws)
        self._stage_fullscreen.pop(ws, None)
        if ws in self._stages:
            self._stages.remove(ws)
        if self._master_stage is ws:
            self._master_stage = self._stages[0] if self._stages else None
            if self._master_stage is not None:
                try:
                    await self._master_stage.send_json({"type": "stage_role", "is_master": True})
                except Exception:
                    pass

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)
        self._stage_fullscreen.pop(ws, None)
        if ws in self._stages:
            self._stages.remove(ws)
        if self._master_stage is ws:
            self._master_stage = self._stages[0] if self._stages else None

    async def broadcast(self, payload: dict[str, Any] | None = None) -> None:
        data = payload or self.snapshot()
        if data.get("type") == "state":
            self.save_room()
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    @staticmethod
    def _make_queue_item(song: dict[str, Any]) -> dict[str, Any]:
        requester = (song.get("requested_by") or "Host").strip()[:40] or "Host"
        return {
            "queue_id": uuid.uuid4().hex[:10],
            "video_id": song["video_id"],
            "title": song.get("title", "Untitled"),
            "channel": song.get("channel", "YouTube"),
            "duration": int(song.get("duration") or 0),
            "duration_text": song.get("duration_text", "--:--"),
            "thumbnail": song.get("thumbnail", ""),
            "is_karaoke": bool(song.get("is_karaoke", False)),
            "requested_by": requester,
        }

    async def enqueue(self, song: dict[str, Any], play_now: bool = False) -> dict[str, Any]:
        async with self._lock:
            item = self._make_queue_item(song)
            if play_now:
                self._retire_current_locked()
                self.current_song = item
                self.playback["is_playing"] = True
                self.playback["position"] = 0.0
                self._position_updated_at = time.monotonic()
                self.playback["duration"] = float(item["duration"])
                self.playback["seek_to"] = 0.0
                self.playback["seek_nonce"] += 1
                self.lyrics["lang"] = None
                self.lyrics["lrc_id"] = None
                self.lyrics["offset_ms"] = 0
            else:
                self._add_to_queue_locked([item])
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def next_song(self) -> dict[str, Any]:
        async with self._lock:
            just_played = self.current_song["video_id"] if self.current_song else None
            self._retire_current_locked()
            if self.queue:
                self._start_round_if_done_locked(just_played)
                nxt = self.queue.pop(0)
                self.current_song = nxt
                self.playback["is_playing"] = True
                self.playback["position"] = 0.0
                self._position_updated_at = time.monotonic()
                self.playback["duration"] = float(nxt["duration"])
                self.playback["seek_to"] = 0.0
                self.playback["seek_nonce"] += 1
                self.lyrics["lang"] = None
                self.lyrics["lrc_id"] = None
                self.lyrics["offset_ms"] = 0
            else:
                self.current_song = None
                self.playback["is_playing"] = False
                self.playback["position"] = 0.0
                self.playback["duration"] = 0.0
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def play_queue_item(self, queue_id: str) -> dict[str, Any]:
        async with self._lock:
            idx = next((i for i, q in enumerate(self.queue) if q["queue_id"] == queue_id), -1)
            if idx != -1:
                item = self.queue.pop(idx)
                self._retire_current_locked()
                self.current_song = item
                self.playback["is_playing"] = True
                self.playback["position"] = 0.0
                self._position_updated_at = time.monotonic()
                self.playback["duration"] = float(item["duration"])
                self.playback["seek_to"] = 0.0
                self.playback["seek_nonce"] += 1
                self.lyrics["lang"] = None
                self.lyrics["lrc_id"] = None
                self.lyrics["offset_ms"] = 0
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def remove_queue_item(self, queue_id: str) -> dict[str, Any]:
        async with self._lock:
            self.queue = [q for q in self.queue if q["queue_id"] != queue_id]
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def move_queue_item(self, queue_id: str, direction: str) -> dict[str, Any]:
        async with self._lock:
            idx = next((i for i, q in enumerate(self.queue) if q["queue_id"] == queue_id), -1)
            if idx != -1:
                if direction == "up" and idx > 0:
                    self.queue[idx - 1], self.queue[idx] = self.queue[idx], self.queue[idx - 1]
                elif direction == "down" and idx < len(self.queue) - 1:
                    self.queue[idx + 1], self.queue[idx] = self.queue[idx], self.queue[idx + 1]
                elif direction == "top" and idx > 0:
                    item = self.queue.pop(idx)
                    self.queue.insert(0, item)
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def reorder_queue_item(self, queue_id: str, new_index: int) -> dict[str, Any]:
        async with self._lock:
            idx = next((i for i, q in enumerate(self.queue) if q["queue_id"] == queue_id), -1)
            if idx != -1:
                item = self.queue.pop(idx)
                clamped = max(0, min(len(self.queue), int(new_index)))
                self.queue.insert(clamped, item)
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def clear_queue(self) -> dict[str, Any]:
        async with self._lock:
            self.queue.clear()
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def toggle_song_karaoke(
        self, queue_id: str | None = None, is_karaoke: bool | None = None
    ) -> dict[str, Any]:
        async with self._lock:
            target = None
            if queue_id is None:
                target = self.current_song
            else:
                target = next((q for q in self.queue if q["queue_id"] == queue_id), None)
            if target is not None:
                new_val = (
                    (not bool(target.get("is_karaoke", False)))
                    if is_karaoke is None
                    else bool(is_karaoke)
                )
                target["is_karaoke"] = new_val
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def update_playback(
        self,
        *,
        is_playing: bool | None = None,
        seek_to: float | None = None,
        volume: float | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            if is_playing is True and self.current_song is None and self.queue:
                self._start_round_if_done_locked(None)
                nxt = self.queue.pop(0)
                self.current_song = nxt
                self.playback["is_playing"] = True
                self.playback["position"] = 0.0
                self._position_updated_at = time.monotonic()
                self.playback["duration"] = float(nxt["duration"])
                self.playback["seek_to"] = 0.0
                self.playback["seek_nonce"] += 1
                self.lyrics["lang"] = None
                self.lyrics["lrc_id"] = None
                self.lyrics["offset_ms"] = 0
            elif is_playing is not None:
                self.playback["is_playing"] = is_playing
                self._position_updated_at = time.monotonic()
            if seek_to is not None:
                clamped = max(0.0, float(seek_to))
                self.playback["position"] = clamped
                self._position_updated_at = time.monotonic()
                self.playback["seek_to"] = clamped
                self.playback["seek_nonce"] += 1
            if volume is not None:
                self.playback["volume"] = max(0.0, min(1.0, float(volume)))
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def report_progress(
        self, position: float, duration: float | None = None, sender: WebSocket | None = None
    ) -> None:
        """Called periodically by Master Stage player to keep all screens & Controller synced."""
        if sender is not None and self._master_stage is not None and sender is not self._master_stage:
            return
        async with self._lock:
            self.playback["position"] = max(0.0, float(position))
            self._position_updated_at = time.monotonic()
            if duration is not None and duration > 0:
                self.playback["duration"] = float(duration)
            payload = {
                "type": "progress",
                "position": self.playback["position"],
                "duration": self.playback["duration"],
                "is_playing": self.playback["is_playing"],
                "queue_id": self.current_song["queue_id"] if self.current_song else None,
            }
        await self.broadcast(payload)

    async def update_audio_fx(
        self,
        *,
        vocal_cut: bool | None = None,
        vocal_cut_strength: float | None = None,
        guide_vocal: bool | None = None,
        guide_vocal_level: float | None = None,
        pitch_semitones: int | None = None,
        eq_preset: str | None = None,
        eq_bands: list[float] | None = None,
        audio_enhance: bool | None = None,
        sfx_volume: float | None = None,
        loudness_match: bool | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            if vocal_cut is not None:
                self.audio_fx["vocal_cut"] = bool(vocal_cut)
                if not self.audio_fx["vocal_cut"]:
                    self.audio_fx["guide_vocal"] = False
            if guide_vocal is not None:
                self.audio_fx["guide_vocal"] = bool(guide_vocal)
                if self.audio_fx["guide_vocal"]:
                    # The guide vocal rides on the vocal-cut (AI instrumental) path.
                    self.audio_fx["vocal_cut"] = True
            if self.audio_fx["vocal_cut"] and (vocal_cut or guide_vocal):
                self.listen_mode = False
            if guide_vocal_level is not None:
                self.audio_fx["guide_vocal_level"] = max(0.0, min(1.5, float(guide_vocal_level)))
            if vocal_cut_strength is not None:
                self.audio_fx["vocal_cut_strength"] = max(0.0, min(1.0, float(vocal_cut_strength)))
            if pitch_semitones is not None:
                self.audio_fx["pitch_semitones"] = max(-10, min(10, int(pitch_semitones)))
            eq_before = (self.audio_fx["eq_preset"], list(self.audio_fx["eq_bands"]))
            if eq_preset is not None:
                self.audio_fx["eq_preset"] = eq_preset
            if eq_bands is not None and len(eq_bands) == 5:
                self.audio_fx["eq_bands"] = _clean_bands(eq_bands) or self.audio_fx["eq_bands"]
            if (self.audio_fx["eq_preset"], self.audio_fx["eq_bands"]) != eq_before:
                self._save_eq()
            if audio_enhance is not None:
                self.audio_fx["audio_enhance"] = bool(audio_enhance)
            if sfx_volume is not None:
                self.audio_fx["sfx_volume"] = max(0.0, min(1.5, float(sfx_volume)))
            if loudness_match is not None and bool(loudness_match) != self.audio_fx["loudness_match"]:
                self.audio_fx["loudness_match"] = bool(loudness_match)
                save_setting("loudness_match", bool(loudness_match))
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    def _save_eq(self) -> None:
        save_setting("eq", {"preset": self.audio_fx["eq_preset"], "bands": self.audio_fx["eq_bands"]})

    def _save_eq_profiles(self) -> None:
        save_setting("eq_profiles", self.eq_profiles)

    async def save_eq_profile(self, name: str, bands: list[float] | None = None) -> dict[str, Any]:
        """Save bands (or the EQ in use) under name, replacing a profile of the same name,
        and make it the EQ in use. ValueError for a bad name or a full list."""
        name = " ".join(str(name).split())[:EQ_PROFILE_NAME_MAX]
        if not name:
            raise ValueError("ตั้งชื่อโปรไฟล์ก่อน")
        async with self._lock:
            clean = _clean_bands(bands) if bands is not None else list(self.audio_fx["eq_bands"])
            if not clean:
                raise ValueError("ค่า EQ ไม่ถูกต้อง")
            same = next((p for p in self.eq_profiles if p["name"].casefold() == name.casefold()), None)
            if same:
                same["name"] = name
                same["bands"] = clean
                profile = same
            else:
                if len(self.eq_profiles) >= EQ_PROFILES_MAX:
                    raise ValueError(f"เก็บได้สูงสุด {EQ_PROFILES_MAX} โปรไฟล์ ลบอันเก่าก่อน")
                profile = {"id": uuid.uuid4().hex[:8], "name": name, "bands": clean}
                self.eq_profiles.append(profile)
            self._save_eq_profiles()
            self.audio_fx["eq_preset"] = f"profile:{profile['id']}"
            self.audio_fx["eq_bands"] = list(clean)
            self._save_eq()
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def apply_eq_profile(self, profile_id: str) -> dict[str, Any]:
        async with self._lock:
            profile = next((p for p in self.eq_profiles if p["id"] == profile_id), None)
            if profile is None:
                raise KeyError(profile_id)
            self.audio_fx["eq_preset"] = f"profile:{profile_id}"
            self.audio_fx["eq_bands"] = list(profile["bands"])
            self._save_eq()
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def delete_eq_profile(self, profile_id: str) -> dict[str, Any]:
        """Remove a profile. The EQ in use stays as it sounds (marked custom if it was this one)."""
        async with self._lock:
            before = len(self.eq_profiles)
            self.eq_profiles = [p for p in self.eq_profiles if p["id"] != profile_id]
            if len(self.eq_profiles) == before:
                raise KeyError(profile_id)
            self._save_eq_profiles()
            if self.audio_fx["eq_preset"] == f"profile:{profile_id}":
                self.audio_fx["eq_preset"] = "custom"
                self._save_eq()
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def update_lyrics(
        self,
        *,
        mode: str | None = None,
        lang: str | None = None,
        offset_ms: int | None = None,
        lrc_id: int | None = None,
        reset_lrc: bool = False,
        duet_colors: bool | None = None,
        line_style: str | None = None,
        look: str | None = None,
        lead_ms: int | None = None,
        font_scale: float | None = None,
        band_color: str | None = None,
        band_opacity: int | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            color = _clean_band_color(band_color)
            if color and color != self.lyrics["band_color"]:
                self.lyrics["band_color"] = color
                save_setting("lyric_band_color", color)
            opacity = _clean_band_opacity(band_opacity)
            if opacity is not None and opacity != self.lyrics["band_opacity"]:
                self.lyrics["band_opacity"] = opacity
                save_setting("lyric_band_opacity", opacity)
            scale = _clean_font_scale(font_scale)
            if scale is not None and scale != self.lyrics["font_scale"]:
                self.lyrics["font_scale"] = scale
                save_setting("lyric_font_scale", scale)
            if look in LYRIC_LOOKS and look != self.lyrics["look"]:
                self.lyrics["look"] = look
                save_setting("lyric_look", look)
            if line_style in LINE_STYLES and line_style != self.lyrics["line_style"]:
                self.lyrics["line_style"] = line_style
                save_setting("lyric_line_style", line_style)
            lead = _clean_lead_ms(lead_ms)
            if lead is not None and lead != self.lyrics["lead_ms"]:
                self.lyrics["lead_ms"] = lead
                save_setting("lyric_lead_ms", lead)
            if mode in ("auto", "always", "off"):
                self.lyrics["mode"] = mode
            if duet_colors is not None:
                self.lyrics["duet_colors"] = bool(duet_colors)
            if lang is not None:
                self.lyrics["lang"] = lang or None
            if offset_ms is not None:
                self.lyrics["offset_ms"] = max(-60000, min(60000, int(offset_ms)))
            if reset_lrc:
                self.lyrics["lrc_id"] = None
            elif lrc_id is not None:
                self.lyrics["lrc_id"] = int(lrc_id)
                self.lyrics["offset_ms"] = 0
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def set_guest_requests_enabled(self, enabled: bool) -> dict[str, Any]:
        async with self._lock:
            self.guest_requests_enabled = bool(enabled)
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def set_guest_feedback_enabled(self, enabled: bool) -> dict[str, Any]:
        async with self._lock:
            self.guest_feedback_enabled = bool(enabled)
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    # ----- Guest reactions and stars -------------------------------------------------

    def _feedback_for_current(self) -> str | None:
        """queue_id of the song on stage, with its reactions and votes (reset when the
        song changes)."""
        qid = self.current_song.get("queue_id") if self.current_song else None
        if qid != self._feedback_queue_id:
            self._feedback_queue_id = qid
            self._votes = {}
            self._reaction_counts = {}
        return qid

    def rating_open(self) -> bool:
        """Stars can be given in the song's last RATING_OPEN_LAST_S seconds."""
        if not self.guest_feedback_enabled or self.listen_mode or self.current_song is None:
            return False
        _vid, pos = self.current_playhead()
        dur = float(self.playback.get("duration") or self.current_song.get("duration") or 0)
        return dur > 0 and dur - pos <= RATING_OPEN_LAST_S

    def _feedback_snapshot(self) -> dict[str, Any]:
        qid = self._feedback_for_current()
        return {
            "enabled": self.guest_feedback_enabled,
            "queue_id": qid,
            "rating_open": self.rating_open(),
            "votes": len(self._votes),
            "reactions": list(REACTIONS),
            "open_last_s": RATING_OPEN_LAST_S,
        }

    async def add_reaction(self, emoji: str, name: str = "") -> dict[str, Any]:
        if not self.guest_feedback_enabled:
            raise PermissionError("ผู้ควบคุมปิดรีแอคชันไว้")
        if emoji not in REACTIONS:
            raise ValueError("unknown reaction")
        qid = self._feedback_for_current()
        if qid is None:
            raise ValueError("ยังไม่มีเพลงที่กำลังเล่น")
        self._reaction_counts[emoji] = self._reaction_counts.get(emoji, 0) + 1
        event = {"type": "reaction", "emoji": emoji, "name": name.strip()[:20], "queue_id": qid}
        await self.broadcast(event)
        return event

    async def add_vote(self, queue_id: str, device: str, stars: int, name: str = "") -> dict[str, Any]:
        qid = self._feedback_for_current()
        if not self.guest_feedback_enabled:
            raise PermissionError("ผู้ควบคุมปิดการให้คะแนนไว้")
        if qid is None or queue_id != qid:
            raise ValueError("เพลงนี้จบไปแล้ว")
        if not self.rating_open():
            raise ValueError(f"ให้ดาวได้ช่วง {RATING_OPEN_LAST_S} วินาทีสุดท้ายของเพลง")
        singer = str(self.current_song.get("requested_by") or "").strip().casefold()
        if singer and singer != "host" and name.strip().casefold() == singer:
            raise PermissionError("ให้คะแนนเพลงของตัวเองไม่ได้")
        self._votes[device] = max(1, min(5, int(stars)))
        event = {"type": "rating", "queue_id": qid, "votes": len(self._votes)}
        await self.broadcast(event)
        return {**event, "stars": self._votes[device]}

    async def announce_rating_if_open(self) -> None:
        """Called every couple of seconds: when a song reaches its last minute, tell the
        pages, so guests see the stars without reloading; and again if the host seeks
        back out of it (and in again)."""
        qid = self._feedback_for_current()
        if not qid:
            return
        is_open = self.rating_open()
        told_open = self._rating_announced == (qid, True)
        if is_open != told_open:
            self._rating_announced = (qid, is_open)
            await self.broadcast(self.snapshot())

    async def set_auto_score_enabled(self, enabled: bool) -> dict[str, Any]:
        async with self._lock:
            self.auto_score_enabled = bool(enabled)
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    def _shuffling(self) -> bool:
        return self.listen_mode and self.listen_shuffle

    def _looping(self) -> bool:
        return self.listen_mode and self.listen_loop

    def _played_from(self) -> int:
        """Where this round's played songs start (they wait at the end of the queue)."""
        return next((i for i, q in enumerate(self.queue) if q.get("played")), len(self.queue))

    def _add_to_queue_locked(self, items: list[dict[str, Any]]) -> None:
        """At the end of the songs still to play this round (before the ones that played
        already); while listen mode shuffles, each at a random place among them. The
        queue shows the real order, so what plays next is what Control shows next."""
        for item in items:
            end = self._played_from()
            where = random.randint(0, end) if self._shuffling() else end
            self.queue.insert(where, item)

    def _shuffle_queue_locked(self) -> None:
        """Mix the songs still to play this round; those that played stay behind them."""
        end = self._played_from()
        waiting, played = self.queue[:end], self.queue[end:]
        random.shuffle(waiting)
        random.shuffle(played)
        self.queue = waiting + played

    def _retire_current_locked(self) -> None:
        """The song leaving the stage: while listen mode loops, back to the end of the
        queue for the next round, instead of gone."""
        if self._looping() and self.current_song is not None:
            self.queue.append({**self.current_song, "played": True})

    def _start_round_if_done_locked(self, just_played: str | None) -> None:
        """Every song has played this round: the next round starts (mixed again when
        shuffling, never with the song that just played, unless it is the only one)."""
        if not self._looping() or not self.queue or not all(q.get("played") for q in self.queue):
            return
        for q in self.queue:
            q.pop("played", None)
        if self.listen_shuffle:
            random.shuffle(self.queue)
            if len(self.queue) > 1 and self.queue[0]["video_id"] == just_played:
                swap = random.randint(1, len(self.queue) - 1)
                self.queue[0], self.queue[swap] = self.queue[swap], self.queue[0]

    def _forget_rounds_locked(self) -> None:
        for q in self.queue:
            q.pop("played", None)

    async def set_listen_loop(self, enabled: bool) -> dict[str, Any]:
        """Off: the songs that played this round stay in line as ordinary songs."""
        async with self._lock:
            self.listen_loop = bool(enabled)
            if not self.listen_loop:
                self._forget_rounds_locked()
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def set_listen_shuffle(self, enabled: bool) -> dict[str, Any]:
        """Turning it on mixes the songs in line now; turning it off keeps that order."""
        async with self._lock:
            enabled = bool(enabled)
            if enabled and not self.listen_shuffle and self.listen_mode:
                self._shuffle_queue_locked()
            self.listen_shuffle = enabled
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    def _apply_listen_mode_locked(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self.listen_mode:
            if enabled:
                self.audio_fx["vocal_cut"] = False
                self.audio_fx["guide_vocal"] = False
                self.audio_fx["audio_enhance"] = True
            return

        self.listen_mode = enabled
        if not enabled:
            self._forget_rounds_locked()  # karaoke: every song in line is simply waiting
        if enabled and self.listen_shuffle:
            self._shuffle_queue_locked()
        if enabled:
            # EQ is the room's main setting: listen mode never touches it.
            self._saved_karaoke_fx = {
                "pitch_semitones": self.audio_fx.get("pitch_semitones", 0),
                "audio_enhance": bool(self.audio_fx.get("audio_enhance", True)),
            }
            self.audio_fx["vocal_cut"] = False
            self.audio_fx["guide_vocal"] = False
            self.audio_fx["pitch_semitones"] = 0
            self.audio_fx["audio_enhance"] = True
        elif self._saved_karaoke_fx is not None:
            self.audio_fx["pitch_semitones"] = self._saved_karaoke_fx["pitch_semitones"]
            self.audio_fx["audio_enhance"] = self._saved_karaoke_fx["audio_enhance"]
            self._saved_karaoke_fx = None

    async def set_listen_mode(self, enabled: bool) -> dict[str, Any]:
        async with self._lock:
            self._apply_listen_mode_locked(enabled)
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def load_playlist_songs(
        self,
        songs: list[dict[str, Any]],
        *,
        replace: bool = True,
        listen_mode: bool | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            if listen_mode is not None:
                self._apply_listen_mode_locked(listen_mode)

            items = [self._make_queue_item(s) for s in songs]
            if self._shuffling():
                random.shuffle(items)  # the first song to play is a random one too
            if replace:
                self.queue.clear()
                if items:
                    first = items.pop(0)
                    self.current_song = first
                    self.playback["is_playing"] = True
                    self.playback["position"] = 0.0
                    self._position_updated_at = time.monotonic()
                    self.playback["duration"] = float(first["duration"])
                    self.playback["seek_to"] = 0.0
                    self.playback["seek_nonce"] += 1
                    self.lyrics["lang"] = None
                    self.lyrics["lrc_id"] = None
                    self.lyrics["offset_ms"] = 0
                else:
                    self.current_song = None
                    self.playback["is_playing"] = False
                    self.playback["position"] = 0.0
                    self.playback["duration"] = 0.0
                self.queue.extend(items)
            else:
                if self.current_song is None and items:
                    first = items.pop(0)
                    self.current_song = first
                    self.playback["is_playing"] = True
                    self.playback["position"] = 0.0
                    self._position_updated_at = time.monotonic()
                    self.playback["duration"] = float(first["duration"])
                    self.playback["seek_to"] = 0.0
                    self.playback["seek_nonce"] += 1
                    self.lyrics["lang"] = None
                    self.lyrics["lrc_id"] = None
                    self.lyrics["offset_ms"] = 0
                self._add_to_queue_locked(items)
            snap = self.snapshot()
        await self.broadcast(snap)
        return snap

    async def trigger_sfx(self, effect: str, **extra: Any) -> dict[str, Any]:
        event: dict[str, Any] = {
            "type": "sfx",
            "effect": effect,
            "song_title": self.current_song["title"] if self.current_song else None,
            "requester": self.current_song.get("requested_by") if self.current_song else None,
            **extra,
        }
        if effect == "score" and "guest_rating" not in event and "score" not in event:
            event["score"] = secrets.randbelow(21) + 80
        await self.broadcast(event)
        return event

    async def trigger_auto_score(self, queue_id: str | None) -> dict[str, Any] | None:
        """Near a song's end: the singing score (if that is on) and the guests' stars
        (if any guest gave them), shown side by side on stage when there are both.
        Reaction totals go along."""
        if self.listen_mode or not self.current_song or not queue_id:
            return None
        if self.current_song["queue_id"] != queue_id:
            return None
        if self._last_auto_scored_queue_id == queue_id:
            return None
        self._feedback_for_current()
        votes = list(self._votes.values()) if self.guest_feedback_enabled else []
        if not votes and not self.auto_score_enabled:
            return None
        self._last_auto_scored_queue_id = queue_id
        extra: dict[str, Any] = {}
        if self.guest_feedback_enabled and self._reaction_counts:
            extra["reactions"] = {e: n for e, n in self._reaction_counts.items() if n}
        if votes:
            extra["guest_rating"] = {"average": round(sum(votes) / len(votes), 1), "votes": len(votes)}
        if self.auto_score_enabled:
            extra["score"] = secrets.randbelow(21) + 80
        return await self.trigger_sfx("score", **extra)

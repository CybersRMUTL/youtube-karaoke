"""Every song at the same loudness.

YouTube songs differ by up to 9 dB or more (an old recording at -15 LUFS, a modern
master at -6), so the room had to keep turning the volume. The Stage now plays each
song at one target loudness: the song's integrated loudness (EBU R128) is measured from
the cached video with ffmpeg, about 0.2 s a song, and kept beside it. YouTube is never
asked: only songs already here are measured.

The AI instrumental is measured too. Without the singing it is 2-6 dB quieter than the
song, which made vocal cut sound as if the music went away; it is raised back to the
song's loudness.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from app.ai_vocal_service import get_chunk_path, load_manifest
from app.youtube_service import CACHE_DIR, validate_video_id

TARGET_LUFS = -10.0  # about the middle of the songs people sing here; loud masters come down a little
MAX_BOOST_DB = 8.0  # a very quiet recording is raised this much at most; the Stage's limiter keeps peaks safe
MAX_CUT_DB = 8.0
MAX_INST_BOOST_DB = 6.0
_VERSION = 1

_LUFS = re.compile(r"Integrated loudness:\s*\n\s*I:\s*(-?\d+(?:\.\d+)?) LUFS")
_lock = threading.Lock()
_running: dict[str, threading.Lock] = {}


def _path(video_id: str) -> Path:
    validate_video_id(video_id)
    return CACHE_DIR / f"{video_id}.loudness.json"


def measure_lufs(inputs: list[Path]) -> float | None:
    """Integrated loudness of the audio of these files played one after another."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not inputs or not all(p.exists() for p in inputs):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        if len(inputs) == 1:
            src = ["-i", str(inputs[0])]
        else:
            listing = Path(tmp) / "list.txt"
            listing.write_text("".join(f"file '{p.resolve()}'\n" for p in inputs), encoding="utf-8")
            src = ["-f", "concat", "-safe", "0", "-i", str(listing)]
        try:
            run = subprocess.run(
                [ffmpeg, "-hide_banner", "-nostats", *src, "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
                capture_output=True,
                text=True,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
    m = _LUFS.search(run.stderr or "")
    if not m:
        return None
    value = float(m.group(1))
    return value if value > -70 else None  # silence


def _load(video_id: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(video_id).read_text(encoding="utf-8"))
        return data if data.get("version") == _VERSION else {}
    except (OSError, ValueError):
        return {}


def _save(video_id: str, data: dict[str, Any]) -> None:
    data["version"] = _VERSION
    tmp = _path(video_id).with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(_path(video_id))


def _done_chunks(video_id: str) -> list[dict[str, Any]]:
    manifest = load_manifest(video_id) or {}
    return [c for c in manifest.get("chunks") or [] if c.get("done")]


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def loudness(video_id: str) -> dict[str, Any]:
    """{song_gain_db, inst_gain_db, lufs, inst_lufs}. The song's gain brings it to the
    target; the instrumental's gain brings the AI music back to the song's loudness
    (0 until enough of it is separated to measure). Measured once and kept; the
    instrumental again only while its separation is still growing."""
    with _lock:
        one = _running.setdefault(video_id, threading.Lock())
    with one:
        data = _load(video_id)
        changed = False
        mp4 = CACHE_DIR / f"{video_id}.mp4"
        if "lufs" not in data and mp4.exists():
            data["lufs"] = measure_lufs([mp4])
            changed = True
        done = _done_chunks(video_id)
        # Enough music to measure (about 30 s); measured again only when it has grown.
        if data.get("lufs") is not None and len(done) >= 2 and data.get("inst_chunks") != len(done):
            paths = [get_chunk_path(video_id, c["index"]) for c in done]
            inst = measure_lufs(paths)
            if inst is not None:
                data["inst_lufs"] = inst
                data["inst_chunks"] = len(done)
                changed = True
        if changed and data.get("lufs") is not None:
            _save(video_id, data)
    lufs = data.get("lufs")
    inst = data.get("inst_lufs")
    return {
        "lufs": lufs,
        "inst_lufs": inst,
        "song_gain_db": round(_clamp(TARGET_LUFS - lufs, -MAX_CUT_DB, MAX_BOOST_DB), 2) if lufs is not None else 0.0,
        "inst_gain_db": round(_clamp(lufs - inst, 0.0, MAX_INST_BOOST_DB), 2)
        if lufs is not None and inst is not None
        else 0.0,
    }

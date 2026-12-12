"""CPU-friendly AI Vocal Separation using audio-separator (ONNX MDX-Net)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Awaitable, Callable

from app.youtube_service import CACHE_DIR, ensure_media_cached, validate_video_id

MODEL_FILENAME = "UVR-MDX-NET-Inst_HQ_3.onnx"
MODEL_DIR = CACHE_DIR / "models"

_ai_semaphore = asyncio.Semaphore(1)
_ai_locks: dict[str, asyncio.Lock] = {}
_processing_ids: set[str] = set()
_separator_instance = None


def is_ai_available() -> bool:
    """Return True if audio-separator and its runtime deps are installed."""
    return (
        importlib.util.find_spec("audio_separator") is not None
        and importlib.util.find_spec("audioread") is not None
    )


def get_instrumental_path(video_id: str) -> Path:
    validate_video_id(video_id)
    return CACHE_DIR / f"{video_id}.inst.mp3"


def get_vocal_map_path(video_id: str) -> Path:
    validate_video_id(video_id)
    return CACHE_DIR / f"{video_id}.vocal.json"


def load_vocal_activity(video_id: str) -> dict | None:
    """Return the cached vocal-activity map ({frame_ms, activity[0..1]}) or None."""
    path = get_vocal_map_path(video_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("activity"):
        return None
    return data


VOCAL_FRAME_MS = 100


def _compute_vocal_activity(vocal_wav: Path, frame_ms: int = VOCAL_FRAME_MS) -> dict:
    """Compute a normalized per-frame vocal loudness envelope from the AI vocal stem."""
    import numpy as np

    sr = 8000
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(vocal_wav), "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    hop = sr * frame_ms // 1000
    n = len(samples) // hop
    if n == 0:
        return {"frame_ms": frame_ms, "activity": []}
    frames = samples[: n * hop].reshape(n, hop)
    rms = np.sqrt(np.mean(frames**2, axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    loud = float(np.percentile(db, 95))
    # Map [loud-30dB .. loud-6dB] -> [0..1]; separation bleed sits well below this window.
    act = np.clip((db - (loud - 30.0)) / 24.0, 0.0, 1.0)
    return {"frame_ms": frame_ms, "activity": [round(float(v), 2) for v in act]}


def get_ai_status(video_id: str) -> dict[str, bool]:
    validate_video_id(video_id)
    inst_path = get_instrumental_path(video_id)
    ready = inst_path.exists() and inst_path.stat().st_size > 0
    return {
        "available": is_ai_available(),
        "ready": ready,
        "processing": video_id in _processing_ids,
    }


def _get_separator():
    global _separator_instance
    if _separator_instance is None:
        from audio_separator.separator import Separator

        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        _separator_instance = Separator(
            model_file_dir=str(MODEL_DIR),
            output_dir=str(CACHE_DIR),
            output_format="WAV",
            use_autocast=False,
            mdx_params={
                "hop_length": 1024,
                "segment_size": 256,
                "overlap": 0.25,
                "batch_size": 1,
                "enable_denoise": False,
            },
        )
        _separator_instance.load_model(model_filename=MODEL_FILENAME)
    return _separator_instance


def _find_stem(paths: list[Path], keyword: str) -> Path | None:
    for p in paths:
        if f"({keyword})" in p.name and p.exists():
            return p
    return None


def _stray_stems(video_id: str) -> list[Path]:
    """Stems a previous run may have left in CACHE_DIR (older audio-separator output_dir bug)."""
    return sorted(CACHE_DIR.glob(f"{video_id}_(*)_*.wav"))


def _separate_sync(video_id: str, mp4_path: Path, inst_mp3_path: Path) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(CACHE_DIR), prefix=f"sep_{video_id}_") as tmp_dir:
        tmp_path = Path(tmp_dir)

        stems = _stray_stems(video_id)
        if not (_find_stem(stems, "Instrumental") and _find_stem(stems, "Vocals")):
            wav_input = tmp_path / f"{video_id}.wav"
            # Extract stereo 44.1kHz WAV from cached MP4
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(mp4_path), "-vn", "-ac", "2", "-ar", "44100", str(wav_input)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            sep = _get_separator()
            # The loaded model keeps its own copy of output_dir; both must point at tmp_path,
            # otherwise stems land in CACHE_DIR and are never found.
            sep.output_dir = str(tmp_path)
            if getattr(sep, "model_instance", None) is not None:
                sep.model_instance.output_dir = str(tmp_path)
            output_files = sep.separate(str(wav_input))
            stems = []
            for f in output_files:
                p = Path(f)
                stems.append(p if p.is_absolute() else tmp_path / p)
            # Belt and braces: also pick up anything written next to the cache.
            stems += _stray_stems(video_id)

        inst_wav = _find_stem(stems, "Instrumental")
        vocal_wav = _find_stem(stems, "Vocals")
        if inst_wav is None:
            raise RuntimeError(f"AI separation produced no instrumental file for {video_id}")

        if vocal_wav is not None:
            try:
                activity = _compute_vocal_activity(vocal_wav)
                get_vocal_map_path(video_id).write_text(json.dumps(activity))
            except Exception as exc:  # vocal map is optional; never fail the instrumental
                print(f"[AI Vocal] Vocal map failed for {video_id}: {exc}", flush=True)

        tmp_mp3 = tmp_path / f"{video_id}.inst.mp3"
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(inst_wav), "-b:a", "192k", str(tmp_mp3)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        shutil.move(str(tmp_mp3), str(inst_mp3_path))

        for p in _stray_stems(video_id):
            p.unlink(missing_ok=True)


async def ensure_ai_instrumental(video_id: str) -> Path:
    """Ensure the AI-separated instrumental MP3 exists for video_id."""
    validate_video_id(video_id)
    if not is_ai_available():
        raise RuntimeError("audio-separator is not installed")

    inst_path = get_instrumental_path(video_id)
    if inst_path.exists() and inst_path.stat().st_size > 0:
        inst_path.touch()
        return inst_path

    lock = _ai_locks.setdefault(video_id, asyncio.Lock())
    async with lock:
        if inst_path.exists() and inst_path.stat().st_size > 0:
            return inst_path
        _processing_ids.add(video_id)
        try:
            mp4_path = await ensure_media_cached(video_id)
            async with _ai_semaphore:
                await asyncio.to_thread(_separate_sync, video_id, mp4_path, inst_path)
        finally:
            _processing_ids.discard(video_id)
    return inst_path


def trigger_ai_separation(
    video_id: str,
    on_ready: Callable[[str], Awaitable[None]] | None = None,
) -> None:
    """Fire-and-forget background AI vocal separation on CPU."""
    if not is_ai_available():
        return

    async def _run() -> None:
        try:
            await ensure_ai_instrumental(video_id)
            if on_ready is not None:
                await on_ready(video_id)
        except Exception as exc:
            print(f"[AI Vocal] Separation failed for {video_id}: {exc}", flush=True)

    try:
        asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        pass

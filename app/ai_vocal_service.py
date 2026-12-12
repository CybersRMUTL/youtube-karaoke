"""CPU-friendly AI Vocal Separation using audio-separator (ONNX MDX-Net)."""

from __future__ import annotations

import asyncio
import importlib.util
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
    """Return True if audio-separator is installed in the current environment."""
    return importlib.util.find_spec("audio_separator") is not None


def get_instrumental_path(video_id: str) -> Path:
    validate_video_id(video_id)
    return CACHE_DIR / f"{video_id}.inst.mp3"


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


def _separate_sync(video_id: str, mp4_path: Path, inst_mp3_path: Path) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(CACHE_DIR), prefix=f"sep_{video_id}_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        wav_input = tmp_path / f"{video_id}.wav"

        # Extract stereo 44.1kHz WAV from cached MP4
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(mp4_path),
                "-vn",
                "-ac",
                "2",
                "-ar",
                "44100",
                str(wav_input),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        sep = _get_separator()
        sep.output_dir = str(tmp_path)
        output_files = sep.separate(str(wav_input))

        # Find the Instrumental stem produced by audio-separator
        inst_wav: Path | None = None
        for f in output_files:
            p = Path(f)
            if not p.is_absolute():
                p = tmp_path / p
            if "(Instrumental)" in p.name or "Instrumental" in p.name:
                inst_wav = p
                break
        if inst_wav is None and output_files:
            p = Path(output_files[0])
            inst_wav = p if p.is_absolute() else (tmp_path / p)

        if not inst_wav or not inst_wav.exists():
            raise RuntimeError(f"AI separation produced no instrumental file for {video_id}")

        tmp_mp3 = tmp_path / f"{video_id}.inst.mp3"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(inst_wav),
                "-b:a",
                "192k",
                str(tmp_mp3),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        shutil.move(str(tmp_mp3), str(inst_mp3_path))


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
        except Exception:
            pass

    try:
        asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        pass

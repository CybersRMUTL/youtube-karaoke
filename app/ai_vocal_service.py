"""AI vocal separation (audio-separator, ONNX MDX-Net) processed progressively in chunks.

Songs are split into short chunks (10s, 20s, then 30s) so the Stage can switch to the AI
instrumental a few seconds after a song starts instead of waiting for the whole track.
Each chunk is separated with a few seconds of context on both sides and trimmed
sample-accurately, then saved as FLAC (no encoder delay, so it lines up with the video).

A single background worker processes one chunk at a time and always prefers the song that
is currently playing, so a long queue never delays the song on stage.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.youtube_service import CACHE_DIR, ensure_media_cached, validate_video_id

# audio-separator draws tqdm progress bars for every chunk; keep server logs readable.
os.environ.setdefault("TQDM_DISABLE", "1")

MODEL_FILENAME = "UVR-MDX-NET-Inst_HQ_3.onnx"
MANIFEST_VERSION = 2  # v2: every chunk also stores the vocal stem (guide vocal mode)
MODEL_DIR = CACHE_DIR / "models"

SAMPLE_RATE = 44100
CHUNK_SCHEDULE_S = (10.0, 20.0)  # first chunks; every later chunk is CHUNK_DEFAULT_S
CHUNK_DEFAULT_S = 30.0
CONTEXT_S = 3.0  # extra audio fed to the model on each side of a chunk
CROSSFADE_S = 0.08  # each chunk (except the last) carries this much extra tail for crossfading
VOCAL_FRAME_MS = 100
FINE_FRAME_MS = 20  # lyric line onsets / sweep

ChunkCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
ReadyCallback = Callable[[str], Awaitable[None]]

def _worker_count() -> int:
    """Chunks separated at the same time. On Apple Silicon two at once finish ~25% more
    audio per second than one (measured on an M4: 2 x 60 s in 14 s instead of 18 s);
    the GPU/Neural Engine is shared, so more than two gains little. An Nvidia GPU also
    takes two. On CPU alone ONNX Runtime already uses every core for one chunk, so a
    second one would only compete with it. KARAOKE_AI_WORKERS."""
    default = 2 if _accelerator() != "cpu" else 1
    try:
        n = int(os.environ.get("KARAOKE_AI_WORKERS", "") or default)
    except ValueError:
        n = default
    return max(1, min(n, 4))


_separators: dict[int, Any] = {}  # worker slot -> its own model session
_separator_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_worker_tasks: dict[int, asyncio.Task] = {}
_priority_provider: Callable[[], tuple[str | None, float]] | None = None
_sec_per_audio_sec = 0.25  # measured separation speed (EMA), used to plan around the playhead


# ---------------------------------------------------------------------------
# Paths, manifest, status
# ---------------------------------------------------------------------------


def is_ai_available() -> bool:
    """Return True if audio-separator and its runtime deps are installed."""
    return (
        importlib.util.find_spec("audio_separator") is not None
        and importlib.util.find_spec("audioread") is not None
        and importlib.util.find_spec("soundfile") is not None
    )


def get_ai_dir(video_id: str) -> Path:
    validate_video_id(video_id)
    return CACHE_DIR / f"{video_id}.ai"


STEMS = ("inst", "vocals")


def get_chunk_path(video_id: str, index: int, stem: str = "inst") -> Path:
    if stem not in STEMS:
        raise ValueError(f"unknown stem {stem!r}")
    suffix = "" if stem == "inst" else f".{stem}"
    return get_ai_dir(video_id) / f"chunk_{int(index):03d}{suffix}.flac"


def get_vocal_map_path(video_id: str) -> Path:
    validate_video_id(video_id)
    return CACHE_DIR / f"{video_id}.vocal.json"


def get_fine_vocal_path(video_id: str) -> Path:
    validate_video_id(video_id)
    return CACHE_DIR / f"{video_id}.vocal{FINE_FRAME_MS}.json"


def remove_ai_cache(video_id: str) -> None:
    """Delete every AI artifact for video_id (used by media cache pruning)."""
    shutil.rmtree(get_ai_dir(video_id), ignore_errors=True)
    get_vocal_map_path(video_id).unlink(missing_ok=True)
    get_fine_vocal_path(video_id).unlink(missing_ok=True)
    for p in CACHE_DIR.glob(f"{video_id}.ctc*.npy"):  # lyric alignment emissions (per language)
        p.unlink(missing_ok=True)
    (CACHE_DIR / f"{video_id}.whisper.json").unlink(missing_ok=True)
    (CACHE_DIR / f"{video_id}.inst.mp3").unlink(missing_ok=True)  # legacy whole-song output


def _manifest_path(video_id: str) -> Path:
    return get_ai_dir(video_id) / "manifest.json"


def load_manifest(video_id: str) -> dict[str, Any] | None:
    path = _manifest_path(video_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if (
        not isinstance(data, dict)
        or data.get("model") != MODEL_FILENAME
        or data.get("version") != MANIFEST_VERSION
    ):
        return None
    return data


_manifest_lock = threading.Lock()


def _save_manifest(video_id: str, manifest: dict[str, Any] | str) -> None:
    """Write the manifest (a dict, or its JSON already made on the event loop so another
    worker can't change it halfway through)."""
    text = manifest if isinstance(manifest, str) else json.dumps(manifest)
    path = _manifest_path(video_id)
    with _manifest_lock:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text)
        os.replace(tmp, path)


def plan_chunks(duration_s: float) -> list[tuple[float, float]]:
    """Split [0, duration) into short-then-longer chunks."""
    chunks: list[tuple[float, float]] = []
    start = 0.0
    idx = 0
    while start < duration_s - 0.01:
        length = CHUNK_SCHEDULE_S[idx] if idx < len(CHUNK_SCHEDULE_S) else CHUNK_DEFAULT_S
        end = min(duration_s, start + length)
        # Avoid a tiny trailing chunk: merge anything shorter than 5s into this one.
        if duration_s - end < 5.0:
            end = duration_s
        chunks.append((round(start, 3), round(end, 3)))
        start = end
        idx += 1
    return chunks


def _public_chunks(manifest: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not manifest:
        return []
    return [
        {"index": c["index"], "start": c["start"], "end": c["end"]}
        for c in manifest.get("chunks", [])
        if c.get("done")
    ]


def get_ai_status(video_id: str) -> dict[str, Any]:
    validate_video_id(video_id)
    manifest = load_manifest(video_id)
    return {
        "available": is_ai_available(),
        "ready": bool(manifest and manifest.get("complete")),
        "processing": video_id in _jobs,
        "duration": manifest.get("duration") if manifest else None,
        "crossfade": CROSSFADE_S,
        "stems": list(STEMS),
        "chunks": _public_chunks(manifest),
    }


def load_vocal_stem(video_id: str):
    """The whole song's separated vocal (mono float32 at SAMPLE_RATE), or None when the
    song has no complete set of vocal stems."""
    mono, complete = load_vocal_prefix(video_id)
    return mono if complete else None


def load_vocal_prefix(video_id: str):
    """(vocal, complete): the separated vocal from the start of the song up to the first
    chunk not separated yet (mono float32 at SAMPLE_RATE), and whether that is the whole
    song. Lets the lyric model listen while the rest is still being separated; the samples
    are exactly those of the finished song's vocal. (None, False) when nothing is ready."""
    manifest = load_manifest(video_id)
    if not manifest:
        return None, False
    try:
        import numpy as np
        import soundfile as sf

        total = int(round(float(manifest["duration"]) * SAMPLE_RATE))
        mono = np.zeros(total, dtype=np.float32)
        ready_to = 0
        complete = True
        for c in sorted(manifest["chunks"], key=lambda c: c["start"]):
            vp = get_chunk_path(video_id, c["index"], "vocals")
            if not ((c.get("done") or manifest.get("complete")) and vp.exists()):
                complete = False
                break
            audio, _sr = sf.read(str(vp), dtype="float32", always_2d=True)
            s = int(round(c["start"] * SAMPLE_RATE))
            n = min(int(round((c["end"] - c["start"]) * SAMPLE_RATE)), len(audio), total - s)
            if n > 0:
                mono[s : s + n] = audio[:n].mean(axis=1)
            ready_to = int(round(c["end"] * SAMPLE_RATE))
        if complete:
            return mono, True
        return (mono[: min(ready_to, total)] if ready_to else None), False
    except Exception as exc:  # corrupt / partial stems
        print(f"[AI Vocal] Reading vocal stems failed for {video_id}: {exc}", flush=True)
        return None, False


def load_fine_vocal_db(video_id: str) -> dict | None:
    """Vocal loudness (dB) per FINE_FRAME_MS frame, built from the separated vocal stems.

    Precise enough to find where each sung line starts and where the singer breathes,
    which the 100 ms activity map is too coarse for. Returns {frame_ms, db} or None when
    the song has no complete set of vocal stems.
    """
    path = get_fine_vocal_path(video_id)
    if path.exists():
        try:
            data = json.loads(path.read_text())
            if isinstance(data, dict) and data.get("db"):
                return data
        except (OSError, ValueError):
            pass
    mono = load_vocal_stem(video_id)
    if mono is None:
        return None
    data = {"frame_ms": FINE_FRAME_MS, "db": _frame_db(mono, FINE_FRAME_MS)}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)
    return data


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


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


def _ort_providers() -> list[str]:
    try:
        import onnxruntime as ort
    except ImportError:
        return []
    try:
        return list(ort.get_available_providers())
    except Exception:
        return []


def _accelerator() -> str:
    """What separates the vocals: "coreml" (Apple Silicon), "cuda" (Nvidia) or "cpu".

    CUDA needs onnxruntime-gpu (requirements-nvidia.txt); the plain onnxruntime package
    only has the CPU (and on a Mac CoreML).
    """
    providers = _ort_providers()
    if platform.system() == "Darwin" and "CoreMLExecutionProvider" in providers:
        return "coreml"
    if "CUDAExecutionProvider" in providers and cuda_works():
        return "cuda"
    return "cpu"


_cuda_checked: bool | None = None
_cuda_lock = threading.Lock()


def cuda_works() -> bool:
    """Whether ONNX Runtime can really run on the Nvidia GPU, tried once on a one-node model.

    onnxruntime-gpu lists CUDA whenever it is installed, but on some machines the GPU
    can't be used (a card too old for CUDA 12, an old driver, a GPU the system has
    switched off: e.g. "CUDA failure 801"). Every model load would then print an
    "EP Error" block and fall back to the CPU; trying here, quietly, means the CPU is
    chosen from the start and the reason is said once, in plain words."""
    global _cuda_checked
    with _cuda_lock:
        if _cuda_checked is None:
            _cuda_checked = _try_cuda()
        return _cuda_checked


def _try_cuda() -> bool:
    import contextlib
    import io
    import re

    out = io.StringIO()
    ok, reason = False, ""
    try:
        import onnxruntime as ort
        from onnx import TensorProto, helper

        _preload_cuda_libraries()
        x = helper.make_tensor_value_info("x", TensorProto.FLOAT, [1])
        y = helper.make_tensor_value_info("y", TensorProto.FLOAT, [1])
        graph = helper.make_graph([helper.make_node("Identity", ["x"], ["y"])], "probe", [x], [y])
        model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
        model.ir_version = min(model.ir_version, 9)
        opts = ort.SessionOptions()
        opts.log_severity_level = 4  # no native warnings either
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            sess = ort.InferenceSession(
                model.SerializeToString(),
                sess_options=opts,
                providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
            )
        ok = "CUDAExecutionProvider" in sess.get_providers()
    except Exception as exc:  # anything at all: the CPU is the safe choice
        out.write(str(exc))
    if not ok:
        m = re.search(r"CUDA failure \d+[^;\n]*|CUDA error[^;\n]*|cudnn[^;\n]*", out.getvalue(), re.I)
        lines = [re.sub(r"^.*?\.py:\d+:\s*", "", ln.strip()) for ln in out.getvalue().splitlines()]
        lines = [ln for ln in lines if ln and not ln.startswith("warnings.warn")]
        cuda_lines = [ln for ln in lines if "cuda" in ln.lower()]
        reason = m.group(0).strip() if m else ((cuda_lines or lines or ["?"])[-1])[:120]
        print(
            f"[AI Vocal] การ์ดจอ Nvidia ใช้แยกเสียงไม่ได้ ({reason}) จึงใช้ CPU แทน\n"
            "           ระบบใช้ได้ตามปกติ แต่แยกเสียงช้ากว่า ถ้าต้องการใช้การ์ดจอ: อัปเดตไดรเวอร์ Nvidia "
            "เป็นรุ่นล่าสุดแล้วรีสตาร์ทเครื่อง\n"
            "           (การ์ดรุ่นเก่ามาก เช่น GeForce 600/700 บางรุ่น ใช้กับระบบนี้ไม่ได้ ใช้ CPU ได้อย่างเดียว)"
        )
    return ok


def _onnx_providers() -> list[Any] | None:
    """CoreML in MLProgram format runs ~3x faster than CPU on Apple Silicon.

    (audio-separator's default CoreML setup uses the older NeuralNetwork format, which is
    slower than plain CPU for this model.) On Nvidia the model runs with CUDA, falling
    back to the CPU for anything CUDA can't run.
    """
    acc = _accelerator()
    if acc == "coreml":
        return [
            ("CoreMLExecutionProvider", {"ModelFormat": "MLProgram", "MLComputeUnits": "ALL"}),
            "CPUExecutionProvider",
        ]
    if acc == "cuda":
        _preload_cuda_libraries()
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    return None


def _preload_cuda_libraries() -> None:
    """onnxruntime-gpu finds CUDA and cuDNN in the nvidia-* pip packages (installed with
    its [cuda,cudnn] extras, or with PyTorch) only once they are loaded, so a machine
    needs no separate CUDA toolkit."""
    try:
        import onnxruntime as ort

        if hasattr(ort, "preload_dlls"):
            ort.preload_dlls()
    except Exception as exc:  # the CPU fallback still works
        print(f"[AI Vocal] could not load the CUDA libraries for onnxruntime: {exc}")


class _ProviderActiveAfterAll(logging.Filter):
    """audio-separator compares the provider we ask for, a (name, options) pair such as
    ("CoreMLExecutionProvider", {...}), against the names the session uses, so it warns
    "could not activate requested provider" even when that provider is running. Drop the
    warning only in that case; a provider that really failed still shows."""

    _PATTERN = re.compile(r"could not activate requested provider \('(\w+)'.*session is using \[(.*?)\]", re.S)

    def filter(self, record: logging.LogRecord) -> bool:
        m = self._PATTERN.search(record.getMessage())
        return not (m and f"'{m.group(1)}'" in m.group(2))


def _get_separator(slot: int = 0):
    with _separator_lock:
        if slot in _separators:
            return _separators[slot]
        from audio_separator.separator import Separator

        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        sep = Separator(
            log_level=logging.WARNING,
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
        if not any(isinstance(f, _ProviderActiveAfterAll) for f in sep.logger.filters):
            sep.logger.addFilter(_ProviderActiveAfterAll())
        providers = _onnx_providers()
        if providers:
            sep.onnx_execution_provider = providers
        sep.load_model(model_filename=MODEL_FILENAME)
        if slot == 0:
            print(f"[AI Vocal] separating vocals on {_accelerator()}, {_worker_count()} at a time")
        _separators[slot] = sep
        return sep


# ---------------------------------------------------------------------------
# Chunk processing (runs in a worker thread)
# ---------------------------------------------------------------------------


def _decode_audio(mp4_path: Path):
    """Decode the whole track to float32 (frames, 2) at SAMPLE_RATE."""
    import numpy as np

    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(mp4_path), "-vn", "-ac", "2", "-ar", str(SAMPLE_RATE),
         "-f", "f32le", "-"],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2)


def _frame_db(mono, frame_ms: int = VOCAL_FRAME_MS) -> list[float]:
    import numpy as np

    hop = SAMPLE_RATE * frame_ms // 1000
    n = len(mono) // hop
    if n == 0:
        return []
    frames = mono[: n * hop].reshape(n, hop)
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1) + 1e-12)
    return [round(float(v), 1) for v in 20 * np.log10(rms)]


def normalize_vocal_db(db_values: list[float]) -> list[float]:
    """Map loudness (dB) to [0..1] relative to the song's loud vocal level."""
    import numpy as np

    if not db_values:
        return []
    db = np.asarray(db_values, dtype=np.float64)
    loud = float(np.percentile(db, 95))
    # [loud-30dB .. loud-6dB] -> [0..1]; separation bleed sits well below this window.
    act = np.clip((db - (loud - 30.0)) / 24.0, 0.0, 1.0)
    return [round(float(v), 2) for v in act]


def _write_flac(path: Path, data) -> None:
    import numpy as np
    import soundfile as sf

    tmp = path.with_suffix(".tmp.flac")
    sf.write(str(tmp), np.clip(data, -1.0, 1.0), SAMPLE_RATE, format="FLAC", subtype="PCM_16")
    os.replace(tmp, path)


def _separate_chunk_sync(
    audio, chunk: dict[str, Any], is_last: bool, inst_path: Path, vocal_path: Path, slot: int = 0
) -> list[float]:
    """Separate one chunk; write instrumental (stereo) and vocal (mono) FLACs.

    Returns the vocal loudness per frame (for lyric alignment).
    """
    import numpy as np

    total = len(audio)
    s = int(round(chunk["start"] * SAMPLE_RATE))
    e = int(round(chunk["end"] * SAMPLE_RATE))
    tail = e if is_last else min(total, e + int(round(CROSSFADE_S * SAMPLE_RATE)))
    ctx = int(round(CONTEXT_S * SAMPLE_RATE))
    in_s, in_e = max(0, s - ctx), min(total, tail + ctx)

    stems = _get_separator(slot).separate_numpy(np.ascontiguousarray(audio[in_s:in_e]), SAMPLE_RATE)
    inst = vocals = None
    for name, arr in stems.items():
        if "instrumental" in name.lower():
            inst = arr
        elif "vocal" in name.lower():
            vocals = arr
    if inst is None or vocals is None:
        raise RuntimeError("AI separation did not return both instrumental and vocal stems")

    a, b = s - in_s, tail - in_s

    def _cut(arr):
        part = np.asarray(arr[a:b], dtype=np.float32)
        if len(part) < b - a:  # model output shorter than input: pad to keep timing exact
            part = np.pad(part, ((0, b - a - len(part)), (0, 0)))
        return part

    _write_flac(inst_path, _cut(inst))
    vocal_mono = _cut(vocals).mean(axis=1)
    _write_flac(vocal_path, vocal_mono)
    return _frame_db(vocal_mono[: e - s])


def _prepare_job_sync(video_id: str, mp4_path: Path, job: dict[str, Any]) -> None:
    audio = _decode_audio(mp4_path)
    job["audio"] = audio
    duration = round(len(audio) / SAMPLE_RATE, 3)
    manifest = load_manifest(video_id)
    if not manifest or abs(float(manifest.get("duration") or 0) - duration) > 0.05:
        get_ai_dir(video_id).mkdir(parents=True, exist_ok=True)
        shutil.rmtree(get_ai_dir(video_id), ignore_errors=True)  # stale chunks from an old layout
        get_ai_dir(video_id).mkdir(parents=True, exist_ok=True)
        manifest = {
            "model": MODEL_FILENAME,
            "version": MANIFEST_VERSION,
            "duration": duration,
            "sample_rate": SAMPLE_RATE,
            "crossfade": CROSSFADE_S,
            "complete": False,
            "chunks": [
                {"index": i, "start": st, "end": en, "done": False}
                for i, (st, en) in enumerate(plan_chunks(duration))
            ],
        }
        _save_manifest(video_id, manifest)
    # A chunk is only usable if its files survived.
    for c in manifest["chunks"]:
        if c.get("done") and not all(get_chunk_path(video_id, c["index"], st).exists() for st in STEMS):
            c["done"] = False
    job["manifest"] = manifest


def _finalize_sync(video_id: str, manifest: dict[str, Any]) -> None:
    db_all: list[float] = []
    for c in manifest["chunks"]:
        db_all.extend(c.get("vocal_db") or [])
    if db_all:
        get_vocal_map_path(video_id).write_text(
            json.dumps({"frame_ms": VOCAL_FRAME_MS, "activity": normalize_vocal_db(db_all)})
        )
    for c in manifest["chunks"]:
        c.pop("vocal_db", None)
    manifest["complete"] = True
    _save_manifest(video_id, manifest)


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


async def warm_up() -> None:
    """Load the model in the background at startup so the first chunk is fast."""
    if not is_ai_available():
        return
    try:
        for slot in range(_worker_count()):
            await asyncio.to_thread(_get_separator, slot)
    except Exception as exc:
        print(f"[AI Vocal] Model warm-up failed: {exc}", flush=True)


def set_priority_provider(provider: Callable[[], tuple[str | None, float]] | None) -> None:
    """Register a callable returning (video_id on stage, playhead seconds).

    That song is processed first, starting from the chunk under the playhead.
    """
    global _priority_provider
    _priority_provider = provider


def _playhead() -> tuple[str | None, float]:
    if _priority_provider is None:
        return None, 0.0
    try:
        vid, pos = _priority_provider()
        return vid, float(pos or 0.0)
    except Exception:
        return None, 0.0


def _next_pending_chunk(
    chunks: list[dict[str, Any]],
    playhead: float | None,
    sec_per_audio_sec: float = 0.25,
) -> dict[str, Any] | None:
    """Pick the chunk to separate next.

    With a playhead (song on stage): the first unfinished chunk that can still be ready
    before playback reaches its end; a chunk the playhead is already deep inside is skipped
    (it would finish too late) and filled in afterwards. Without one: the first unfinished.
    """
    pending = [c for c in chunks if not c.get("done")]
    if not pending:
        return None
    if playhead is not None:
        for c in pending:
            if c["end"] <= playhead:
                continue
            needed = sec_per_audio_sec * (c["end"] - c["start"] + 2 * CONTEXT_S) + 1.0
            if c["start"] >= playhead or c["end"] - playhead > needed:
                return c
    return pending[0]


def _free_chunks(job: dict[str, Any]) -> list[dict[str, Any]]:
    busy = job.get("busy") or set()
    return [c for c in job["manifest"]["chunks"] if not c.get("done") and c["index"] not in busy]


def _job_has_work(job: dict[str, Any]) -> bool:
    """Whether a worker could do something for this song now (another worker may be busy
    with it: preparing it, or separating its last chunks)."""
    if "manifest" not in job:
        return not job.get("preparing")
    if job.get("finalizing"):
        return False
    return bool(_free_chunks(job)) or not job.get("busy")


def _can_start(video_id: str, job: dict[str, Any]) -> bool:
    """A song is separated once its video is here. The worker never downloads it itself:
    downloads go through the queue's paced download (one at a time, gaps, rests after a
    YouTube block); a separate one here would be a second request at the same time."""
    return "manifest" in job or job.get("may_download") or (CACHE_DIR / f"{video_id}.mp4").exists()


def _pick_job() -> str | None:
    ready = {v: j for v, j in _jobs.items() if _job_has_work(j) and _can_start(v, j)}
    if not ready:
        return None
    vid, _pos = _playhead()
    if vid in ready:
        return vid
    # Songs in the room before songs prepared in the background (playlists); among them,
    # one that is already prepared or whose media is already downloaded.
    for background in (False, True):
        for vid, job in ready.items():
            if bool(job.get("background")) == background and (
                "manifest" in job or (CACHE_DIR / f"{vid}.mp4").exists()
            ):
                return vid
    return next(iter(ready))


def is_busy() -> bool:
    """True while any song is waiting for or going through separation."""
    return bool(_jobs)


async def _run_callback(cb: Callable[..., Awaitable[None]] | None, *args: Any) -> None:
    if cb is None:
        return
    try:
        await cb(*args)
    except Exception as exc:
        print(f"[AI Vocal] Callback failed: {exc}", flush=True)


async def _step(video_id: str, slot: int = 0) -> None:
    global _sec_per_audio_sec
    job = _jobs[video_id]
    if "manifest" not in job:
        job["preparing"] = True
        try:
            mp4_path = await ensure_media_cached(video_id)
            await asyncio.to_thread(_prepare_job_sync, video_id, mp4_path, job)
        finally:
            job["preparing"] = False
        return  # the next pick decides which chunk (the playhead may have moved)

    manifest = job["manifest"]
    chunks = manifest["chunks"]
    busy: set[int] = job.setdefault("busy", set())
    on_stage, pos = _playhead()
    pending = _next_pending_chunk(
        _free_chunks(job), pos if on_stage == video_id else None, _sec_per_audio_sec
    )
    if pending is None:
        if busy:
            return  # another worker is finishing this song's last chunk
        job["finalizing"] = True
        await asyncio.to_thread(_finalize_sync, video_id, manifest)
        _jobs.pop(video_id, None)
        await _run_callback(job.get("on_ready"), video_id)
        return

    is_last = pending["index"] == chunks[-1]["index"]
    busy.add(pending["index"])
    started = time.monotonic()
    try:
        vocal_db = await asyncio.to_thread(
            _separate_chunk_sync,
            job["audio"],
            pending,
            is_last,
            get_chunk_path(video_id, pending["index"], "inst"),
            get_chunk_path(video_id, pending["index"], "vocals"),
            slot,
        )
    finally:
        busy.discard(pending["index"])
    audio_len = pending["end"] - pending["start"] + 2 * CONTEXT_S
    _sec_per_audio_sec = 0.7 * _sec_per_audio_sec + 0.3 * ((time.monotonic() - started) / audio_len)
    pending["vocal_db"] = vocal_db
    pending["done"] = True
    await asyncio.to_thread(_save_manifest, video_id, json.dumps(manifest))
    await _run_callback(
        job.get("on_chunk"),
        video_id,
        {"index": pending["index"], "start": pending["start"], "end": pending["end"]},
    )


async def _worker(slot: int) -> None:
    try:
        while _jobs:
            vid = _pick_job()
            if vid is None:
                # The other worker holds the only work left, or the songs left are still
                # downloading.
                await asyncio.sleep(0.5)
                continue
            try:
                await _step(vid, slot)
            except Exception as exc:
                print(f"[AI Vocal] Separation failed for {vid}: {exc}", flush=True)
                _jobs.pop(vid, None)
    finally:
        if _worker_tasks.get(slot) is asyncio.current_task():
            _worker_tasks.pop(slot, None)


def _start_workers(loop: asyncio.AbstractEventLoop) -> None:
    for slot in range(_worker_count()):
        task = _worker_tasks.get(slot)
        if task is None or task.done():
            _worker_tasks[slot] = loop.create_task(_worker(slot))


def trigger_ai_separation(
    video_id: str,
    on_ready: ReadyCallback | None = None,
    on_chunk: ChunkCallback | None = None,
    background: bool = False,
) -> None:
    """Queue background AI separation for video_id (no-op if done or already queued).
    background=True: only when nothing in the room needs the model (playlist songs)."""
    if not is_ai_available():
        return
    validate_video_id(video_id)
    manifest = load_manifest(video_id)
    if manifest and manifest.get("complete"):
        return
    new_job = video_id not in _jobs
    job = _jobs.setdefault(video_id, {})
    if new_job or not background:
        job["background"] = background  # a song asked for by the room is never background
    if on_ready is not None:
        job["on_ready"] = on_ready
    if on_chunk is not None:
        job["on_chunk"] = on_chunk
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _jobs.pop(video_id, None)
        return
    _start_workers(loop)


async def separate_now(video_id: str) -> dict[str, Any]:
    """Run separation for one song to completion (CLI / tests). Returns the final status."""
    done = asyncio.Event()

    async def _ready(_vid: str) -> None:
        done.set()

    trigger_ai_separation(video_id, on_ready=_ready)
    if video_id in _jobs:
        _jobs[video_id]["may_download"] = True  # nothing else will download it here
        while video_id in _jobs and not done.is_set():
            await asyncio.sleep(0.2)
    return get_ai_status(video_id)

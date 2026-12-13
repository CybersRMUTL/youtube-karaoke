"""Where the lyric models (wav2vec2, ~1.2–2.4 GB) are kept.

Hugging Face puts downloads in ~/.cache/huggingface by default: on Windows that is drive C:
even when the project is installed on another drive. So, unless HF_HOME (or HF_HUB_CACHE)
is set, they go to the project's own .cache/huggingface, next to the songs and the vocal
model. A machine that already downloaded them to the default place keeps using those, so
nothing is downloaded twice.

Runs from app/__init__.py, before anything imports huggingface_hub (which reads HF_HOME once).
"""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_HF_HOME = Path(__file__).resolve().parent.parent / ".cache" / "huggingface"
LYRIC_MODEL_DIRS = (
    "models--airesearch--wav2vec2-large-xlsr-53-th",
    "models--jonatasgrosman--wav2vec2-large-xlsr-53-english",
)


def default_hf_home(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    base = env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "huggingface"


def choose_hf_home(env: dict[str, str] | None = None) -> Path | None:
    """The HF_HOME to set, or None to leave things as they are."""
    env = os.environ if env is None else env
    if env.get("HF_HOME") or env.get("HF_HUB_CACHE") or env.get("TRANSFORMERS_CACHE"):
        return None  # chosen by whoever runs it (Docker sets HF_HOME)
    hub = default_hf_home(env) / "hub"
    if any((hub / name).is_dir() for name in LYRIC_MODEL_DIRS):
        return None  # already downloaded there: keep using it
    return PROJECT_HF_HOME


def apply() -> None:
    home = choose_hf_home()
    if home is not None:
        os.environ["HF_HOME"] = str(home)

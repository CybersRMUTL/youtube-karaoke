"""YouTube Karaoke backend package."""

from app import model_cache as _model_cache

# Keep the lyric models in the project folder (see app/model_cache.py), before any import of
# huggingface_hub reads HF_HOME.
_model_cache.apply()

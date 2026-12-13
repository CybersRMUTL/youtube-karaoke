"""Where the lyric models are stored (app/model_cache.py)."""
from __future__ import annotations

from app import model_cache


def test_project_folder_when_nothing_downloaded(tmp_path):
    env = {"XDG_CACHE_HOME": str(tmp_path)}
    assert model_cache.choose_hf_home(env) == model_cache.PROJECT_HF_HOME


def test_keeps_models_already_in_the_default_place(tmp_path):
    (tmp_path / "huggingface" / "hub" / model_cache.LYRIC_MODEL_DIRS[0]).mkdir(parents=True)
    assert model_cache.choose_hf_home({"XDG_CACHE_HOME": str(tmp_path)}) is None


def test_respects_a_chosen_location(tmp_path):
    for key in ("HF_HOME", "HF_HUB_CACHE", "TRANSFORMERS_CACHE"):
        assert model_cache.choose_hf_home({key: "/somewhere", "XDG_CACHE_HOME": str(tmp_path)}) is None

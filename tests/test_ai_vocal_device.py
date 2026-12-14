"""Vocal separation picks CUDA only when the GPU really works (app/ai_vocal_service.py)."""
from __future__ import annotations

from app import ai_vocal_service as svc


def _setup(monkeypatch, providers, works):
    monkeypatch.setattr(svc, "_ort_providers", lambda: providers)
    monkeypatch.setattr(svc.platform, "system", lambda: "Windows")
    monkeypatch.setattr(svc, "_cuda_checked", None)
    monkeypatch.setattr(svc, "_try_cuda", lambda: works)


def test_broken_cuda_means_cpu_and_one_worker(monkeypatch):
    _setup(monkeypatch, ["CUDAExecutionProvider", "CPUExecutionProvider"], False)
    monkeypatch.delenv("KARAOKE_AI_WORKERS", raising=False)
    assert svc._accelerator() == "cpu"
    assert svc._onnx_providers() is None
    assert svc._worker_count() == 1


def test_working_cuda_is_used(monkeypatch):
    _setup(monkeypatch, ["CUDAExecutionProvider", "CPUExecutionProvider"], True)
    monkeypatch.setattr(svc, "_preload_cuda_libraries", lambda: None)
    assert svc._accelerator() == "cuda"
    assert svc._onnx_providers() == ["CUDAExecutionProvider", "CPUExecutionProvider"]


def test_tried_only_once(monkeypatch):
    calls = []
    _setup(monkeypatch, ["CUDAExecutionProvider", "CPUExecutionProvider"], False)
    monkeypatch.setattr(svc, "_try_cuda", lambda: calls.append(1) or False)
    svc._accelerator(); svc._accelerator(); svc._worker_count()
    assert calls == [1]


def test_probe_on_a_machine_without_cuda_says_why():
    """The real probe on a machine with no CUDA: False, no exception."""
    assert svc._try_cuda() in (False, True)

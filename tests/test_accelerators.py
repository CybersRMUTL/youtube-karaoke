"""Which processor separates vocals and listens to the singing, on each kind of machine."""

import sys
import types

from app import ai_vocal_service as av
from app import lyric_align_service as la


def _fake_ort(monkeypatch, providers, system):
    ort = types.SimpleNamespace(get_available_providers=lambda: providers, preload_dlls=lambda: None)
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setattr(av.platform, "system", lambda: system)
    monkeypatch.delenv("KARAOKE_AI_WORKERS", raising=False)
    monkeypatch.setattr(av, "_cuda_checked", True)  # the GPU works (tests/test_ai_vocal_device.py: when not)


def test_an_nvidia_gpu_separates_vocals_with_cuda_two_at_a_time(monkeypatch):
    _fake_ort(monkeypatch, ["CUDAExecutionProvider", "CPUExecutionProvider"], "Linux")
    assert av._accelerator() == "cuda"
    assert av._onnx_providers() == ["CUDAExecutionProvider", "CPUExecutionProvider"]
    assert av._worker_count() == 2


def test_a_mac_uses_coreml_two_at_a_time(monkeypatch):
    _fake_ort(monkeypatch, ["CoreMLExecutionProvider", "CPUExecutionProvider"], "Darwin")
    assert av._accelerator() == "coreml"
    assert av._onnx_providers()[0][0] == "CoreMLExecutionProvider"
    assert av._worker_count() == 2


def test_a_cpu_only_machine_separates_one_chunk_at_a_time(monkeypatch):
    _fake_ort(monkeypatch, ["CPUExecutionProvider"], "Windows")
    assert av._accelerator() == "cpu"
    assert av._onnx_providers() is None  # audio-separator's own CPU setup
    assert av._worker_count() == 1
    monkeypatch.setenv("KARAOKE_AI_WORKERS", "3")
    assert av._worker_count() == 3


def _fake_torch(cuda, mps):
    return types.SimpleNamespace(
        cuda=types.SimpleNamespace(is_available=lambda: cuda),
        backends=types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: mps)),
    )


def test_singing_is_listened_to_on_the_gpu_there_is(monkeypatch):
    monkeypatch.delenv("KARAOKE_ALIGN_DEVICE", raising=False)
    assert la.pick_device(_fake_torch(cuda=True, mps=False)) == "cuda"
    assert la.pick_device(_fake_torch(cuda=False, mps=True)) == "mps"
    assert la.pick_device(_fake_torch(cuda=False, mps=False)) == "cpu"
    monkeypatch.setenv("KARAOKE_ALIGN_DEVICE", "cpu")
    assert la.pick_device(_fake_torch(cuda=True, mps=False)) == "cpu"

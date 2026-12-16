"""The false "could not activate requested provider" warning from audio-separator is
dropped when that provider is in use, and kept when it really is not."""
from __future__ import annotations

import logging

from app.ai_vocal_service import _ProviderActiveAfterAll


def record(msg: str) -> logging.LogRecord:
    return logging.LogRecord("audio_separator", logging.WARNING, __file__, 1, msg, None, None)


def text(requested: str, using: str) -> str:
    return (
        f"ONNX Runtime could not activate requested provider {requested}; session is using "
        f"{using}. This usually means required CUDA/cuDNN runtime libraries are not visible "
        "to the dynamic loader."
    )


def test_coreml_running_is_not_warned_about():
    msg = text("('CoreMLExecutionProvider', {'ModelFormat': 'MLProgram', 'MLComputeUnits': 'ALL'})",
               "['CoreMLExecutionProvider', 'CPUExecutionProvider']")
    assert _ProviderActiveAfterAll().filter(record(msg)) is False


def test_a_provider_that_really_failed_still_warns():
    msg = text("('CUDAExecutionProvider', {'device_id': 0})", "['CPUExecutionProvider']")
    assert _ProviderActiveAfterAll().filter(record(msg)) is True


def test_other_warnings_pass():
    assert _ProviderActiveAfterAll().filter(record("Something else went wrong")) is True

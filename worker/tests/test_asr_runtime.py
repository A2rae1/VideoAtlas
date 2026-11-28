from types import SimpleNamespace

import pytest
from filelock import FileLock

from videoatlas import asr_runtime
from videoatlas.config import Settings
from videoatlas.media import fingerprint


def test_device_and_numeric_path_have_different_cache_identity(tmp_path):
    cpu = Settings(_env_file=None, data=tmp_path, asr_device="cpu")
    gpu = cpu.model_copy(update={"asr_device": "cuda"})
    assert fingerprint(cpu) != fingerprint(gpu)
    assert asr_runtime.compute_type(cpu) == "int8"
    assert asr_runtime.compute_type(gpu) == "int8_float16"


def test_cpu_never_initializes_cuda(tmp_path, monkeypatch):
    monkeypatch.setattr(asr_runtime, "prepare_cuda", lambda _: pytest.fail("CPU must not load CUDA"))
    with asr_runtime.admission(Settings(_env_file=None, data=tmp_path), lambda: None):
        pass


def test_waiting_gpu_task_can_be_cancelled_without_stealing_active_lock(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data=tmp_path, asr_device="cuda")
    monkeypatch.setattr(asr_runtime, "prepare_cuda", lambda _: None)
    lock = FileLock(tmp_path / "asr-cuda.lock")
    checked = []

    def cancelled():
        checked.append(1)
        if len(checked) > 1:
            raise RuntimeError("cancelled")

    with lock:
        with pytest.raises(RuntimeError, match="cancelled"):
            with asr_runtime.admission(settings, cancelled):
                pytest.fail("must not enter")
        assert lock.is_locked
    with asr_runtime.admission(settings, lambda: None):
        pass


def test_missing_gpu_memory_does_not_fall_back_into_cpu_cache(tmp_path, monkeypatch):
    import ctranslate2

    settings = Settings(_env_file=None, data=tmp_path, asr_device="cuda")
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)
    monkeypatch.setattr(asr_runtime.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="200"))
    with pytest.raises(RuntimeError, match="ASR_CUDA_MEMORY_HEADROOM"):
        with asr_runtime.admission(settings, lambda: None):
            pytest.fail("must not enter")
    with FileLock(tmp_path / "asr-cuda.lock").acquire(timeout=0):
        pass

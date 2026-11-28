"""Explicit ASR device selection and a lease-aware, single-GPU admission boundary."""

import os
import subprocess
import threading
from contextlib import contextmanager

from filelock import FileLock, Timeout

from .config import PROJECT

_dll_handles = []
_dll_paths = set()
_dll_lock = threading.Lock()


def compute_type(settings):
    return "int8_float16" if settings.asr_device == "cuda" else "int8"


def prepare_cuda(settings):
    if settings.asr_cuda_libraries and os.name == "nt":
        configured = settings.asr_cuda_libraries
        root = (configured if configured.is_absolute() else PROJECT / configured).resolve()
        required = [root / "nvidia/cublas/bin" / name for name in ("cublas64_12.dll", "cublasLt64_12.dll")]
        required += [
            root / "nvidia/cudnn/bin" / name
            for name in (
                "cudnn64_9.dll",
                "cudnn_graph64_9.dll",
                "cudnn_ops64_9.dll",
                "cudnn_cnn64_9.dll",
                "cudnn_adv64_9.dll",
                "cudnn_engines_precompiled64_9.dll",
                "cudnn_engines_runtime_compiled64_9.dll",
                "cudnn_heuristic64_9.dll",
            )
        ]
        if not all(path.is_file() for path in required):
            raise RuntimeError("ASR_CUDA_LIBRARIES_MISSING")
        with _dll_lock:
            for directory in sorted({str(path.parent) for path in required}):
                if directory not in _dll_paths:
                    _dll_handles.append(os.add_dll_directory(directory))
                    os.environ["PATH"] = directory + os.pathsep + os.environ["PATH"]
                    _dll_paths.add(directory)
    import ctranslate2

    if ctranslate2.get_cuda_device_count() < 1:
        raise RuntimeError("ASR_CUDA_UNAVAILABLE")
    try:
        query = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits", "--id=0"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        free = int(query.stdout.strip())
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise RuntimeError("ASR_CUDA_RESOURCE_QUERY_FAILED") from error
    if free < settings.asr_gpu_min_free_mib:
        raise RuntimeError("ASR_CUDA_MEMORY_HEADROOM")


@contextmanager
def admission(settings, ensure):
    if settings.asr_device == "cpu":
        ensure()
        yield
        return
    settings.data.mkdir(parents=True, exist_ok=True)
    lock = FileLock(settings.data / "asr-cuda.lock")
    while True:
        ensure()
        try:
            lock.acquire(timeout=0.25)
            break
        except Timeout:
            pass
    try:
        ensure()
        prepare_cuda(settings)
        yield
    finally:
        lock.release()

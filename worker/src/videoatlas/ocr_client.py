"""Lease-aware OCR process isolation with bounded messages, memory and owned cleanup."""

import json
import math
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import psutil
from filelock import FileLock, Timeout

from .config import PROJECT
from .telemetry import span


class OcrClient:
    def __init__(self, settings):
        self.settings = settings
        self.process = self.reader = self.stderr = self.lock = None
        self.responses = queue.Queue(2)
        self.done = threading.Event()
        self.owned = {}
        self.mutex = threading.RLock()
        self.metadata = {}

    def _start(self, ensure):
        self.responses = queue.Queue(2)
        self.done = threading.Event()
        self.owned = {}
        self.metadata = {}
        if psutil.virtual_memory().available < 768 * 1024**2:
            raise MemoryError("OCR_PROCESS_MEMORY_LIMIT")
        if os.name != "nt" or self.settings.ocr_dml_runtime is None:
            raise RuntimeError("OCR_DML_RUNTIME_MISSING")
        configured = self.settings.ocr_dml_runtime
        runtime = (configured if configured.is_absolute() else PROJECT / configured).resolve()
        if not (runtime / "onnxruntime/__init__.py").is_file():
            raise RuntimeError("OCR_DML_RUNTIME_MISSING")
        self.settings.data.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(self.settings.data / "ocr-dml.lock")
        while True:
            ensure()
            try:
                self.lock.acquire(timeout=0.25)
                break
            except Timeout:
                pass
        source = Path(__file__).resolve().parents[1]
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "PATH",
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
                "USERPROFILE",
                "LOCALAPPDATA",
                "APPDATA",
            }
        }
        env.update(
            PYTHONPATH=str(runtime) + os.pathsep + str(source),
            PYTHONUTF8="1",
            PYTHONIOENCODING="utf-8",
            HF_HUB_OFFLINE="1",
            HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
            OMP_NUM_THREADS="2",
        )
        self.stderr = tempfile.TemporaryFile()
        self.process = subprocess.Popen(
            [sys.executable, "-m", "videoatlas.ocr_process", "--device", str(self.settings.ocr_dml_device)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.reader = threading.Thread(
            target=self._read,
            args=(self.process.stdout, self.responses, self.done),
            name="ocr-response",
            daemon=True,
        )
        self.reader.start()
        self.metadata = self._wait(ensure, 60)
        if (
            not isinstance(self.metadata, dict)
            or not self.metadata.get("ready")
            or self.metadata.get("provider") != "DmlExecutionProvider"
        ):
            raise RuntimeError("OCR_DML_NOT_ACTIVE")

    @staticmethod
    def _read(stdout, responses, done):
        try:
            while raw := stdout.readline(300_000):
                if len(raw) >= 300_000 or not raw.endswith(b"\n"):
                    raise ValueError("OCR_RESPONSE_LIMIT")
                value = json.loads(raw.decode("utf-8"))
                responses.put(value, timeout=1)
        except Exception as error:  # noqa: BLE001 - protocol errors are delivered without leaking stderr or credentials
            try:
                responses.put(error, timeout=1)
            except queue.Full:
                pass
        finally:
            done.set()

    def _wait(self, ensure, timeout):
        begin = time.monotonic()
        while True:
            ensure()
            if time.monotonic() - begin > timeout:
                raise TimeoutError("OCR_PROCESS_TIMEOUT")
            if self.process.poll() is None:
                try:
                    parent = psutil.Process(self.process.pid)
                    members = [parent, *parent.children(recursive=True)]
                    total = 0
                    for member in members:
                        self.owned[member.pid] = member.create_time()
                        total += member.memory_info().rss
                    if total > 2.5 * 1024**3 or psutil.virtual_memory().available < 512 * 1024**2:
                        raise MemoryError("OCR_PROCESS_MEMORY_LIMIT")
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            if os.fstat(self.stderr.fileno()).st_size > 2_000_000:
                raise RuntimeError("OCR_PROCESS_LOG_LIMIT")
            try:
                value = self.responses.get(timeout=0.1)
            except queue.Empty:
                if self.done.is_set():
                    raise RuntimeError("OCR_PROCESS_EXITED") from None
                continue
            if isinstance(value, Exception):
                raise RuntimeError("OCR_PROCESS_PROTOCOL") from value
            if isinstance(value, dict) and value.get("error") in {
                "OCR_DML_VERSION_MISMATCH",
                "OCR_DML_PROVIDER_MISSING",
                "OCR_LOCAL_MODEL_MISSING",
                "OCR_DML_NOT_ACTIVE",
                "OCR_MODEL_METADATA_MISMATCH",
                "OCR_REQUEST_LIMIT",
                "OCR_INPUT_LIMIT",
                "OCR_RESULT_LIMIT",
                "OCR_DML_EXECUTION_FAILED",
            }:
                raise RuntimeError(value["error"])
            return value

    def recognize(self, path, ensure=lambda: None):
        path = Path(path).resolve()
        if path.suffix.lower() != ".png" or not 0 < path.stat().st_size <= 16 * 1024**2:
            raise ValueError("OCR_INPUT_LIMIT")
        with self.mutex:
            completed = False
            try:
                if self.process is None:
                    with span("media.ocr.initialize") as startup:
                        self._start(ensure)
                        initialization = self.metadata.get("initialization_seconds")
                        if isinstance(initialization, (int, float)) and math.isfinite(initialization):
                            startup.set_attribute("ocr.child.seconds", initialization)
                ensure()
                key = uuid.uuid4().hex
                with span("media.ocr.request") as request_span:
                    self.process.stdin.write(
                        (json.dumps(dict(id=key, path=str(path))) + "\n").encode("utf-8")
                    )
                    self.process.stdin.flush()
                    result = self._wait(ensure, 90)
                    if (
                        not isinstance(result, dict)
                        or result.get("id") != key
                        or not isinstance(result.get("text"), str)
                    ):
                        raise RuntimeError("OCR_PROCESS_PROTOCOL")
                    timings = {"engine": result.get("engine_seconds")}
                    stages = result.get("stage_seconds")
                    if isinstance(stages, list) and len(stages) == 3:
                        timings.update(zip(("detect", "classify", "recognize"), stages, strict=True))
                    for name, seconds in timings.items():
                        if isinstance(seconds, (int, float)) and math.isfinite(seconds) and seconds >= 0:
                            request_span.set_attribute(f"ocr.{name}.seconds", seconds)
                completed = True
                return result["text"]
            finally:
                if not completed:
                    self.close(force=True)

    def close(self, force=False):
        with self.mutex:
            process = self.process
            if process is not None:
                if process.stdin:
                    try:
                        process.stdin.close()
                    except OSError:
                        pass
                if not force:
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
                if process.poll() is None:
                    try:
                        parent = psutil.Process(process.pid)
                        for member in [parent, *parent.children(recursive=True)]:
                            self.owned[member.pid] = member.create_time()
                    except psutil.NoSuchProcess:
                        pass
                for pid, born in reversed(list(self.owned.items())):
                    try:
                        member = psutil.Process(pid)
                        if member.create_time() == born:
                            member.kill()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                process.wait(timeout=5)
                if self.reader:
                    self.reader.join(timeout=3)
                process.stdout.close()
            if self.stderr:
                self.stderr.close()
            if self.lock and self.lock.is_locked:
                self.lock.release()
            self.process = self.reader = self.stderr = self.lock = None

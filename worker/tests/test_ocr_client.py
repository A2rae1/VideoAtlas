"""Real local subprocess protocol/failure tests, without GPU inference."""

import os
import sys
from pathlib import Path

import psutil
import pytest
from filelock import FileLock
from PIL import Image

from videoatlas import ocr_client
from videoatlas.config import Settings
from videoatlas.media import fingerprint


@pytest.fixture
def child(tmp_path, monkeypatch):
    # Exercise the normal Windows launch/reader/resource path, replacing only
    # the child program with a deterministic process rather than an OCR model.
    if os.name != "nt":
        pytest.skip("Windows process admission")
    runtime = tmp_path / "runtime/onnxruntime"
    runtime.mkdir(parents=True)
    (runtime / "__init__.py").touch()
    image = tmp_path / "input.png"
    Image.new("RGB", (16, 16), "white").save(image)
    settings = Settings(_env_file=None, data=tmp_path, ocr_device="dml", ocr_dml_runtime=runtime.parent)
    script = tmp_path / "child.py"
    original = ocr_client.subprocess.Popen
    envs = []
    executable = [sys._base_executable]

    def launch(*args, **kwargs):
        envs.append(kwargs["env"])
        return original([executable[0], str(script)], **kwargs)

    monkeypatch.setattr(ocr_client.subprocess, "Popen", launch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret-never-forward")
    monkeypatch.setenv("ATLAS_INTERNAL_TOKEN", "test-token-never-forward")

    def create(body, launcher=False):
        executable[0] = sys.executable if launcher else sys._base_executable
        script.write_text(
            "import json,sys,time,os\nfrom pathlib import Path\n"
            + "print(json.dumps(dict(ready=True,provider='DmlExecutionProvider')),flush=True)\n"
            + body,
            "utf-8",
        )
        return ocr_client.OcrClient(settings), image, envs

    return create


def test_reuse_close_restart_and_private_environment(child):
    client, image, envs = child(
        "for line in sys.stdin:\n r=json.loads(line);print(json.dumps(dict(id=r['id'],text='test text')),flush=True)\n"
    )
    for _ in range(2):
        assert client.recognize(image) == "test text"
        pid, reader = client.process.pid, client.reader
        assert client.recognize(image) == "test text"
        assert client.process.pid == pid
        client.close()
        assert not psutil.pid_exists(pid) and not reader.is_alive()
    assert len(envs) == 2
    assert all("DEEPSEEK_API_KEY" not in e and "ATLAS_INTERNAL_TOKEN" not in e for e in envs)
    client.close()


@pytest.mark.parametrize(
    "reply",
    [
        "print('broken',flush=True)",
        "print('[]',flush=True)",
        "print(json.dumps(dict(id='wrong',text='x')),flush=True)",
        "print('x'*300001,flush=True)",
        "sys.exit(7)",
    ],
)
def test_crash_and_invalid_response_release_process_and_lock(child, reply):
    client, image, _ = child("line=sys.stdin.readline()\n" + reply + "\n")
    with pytest.raises(RuntimeError, match="OCR_PROCESS"):
        client.recognize(image)
    assert client.process is None
    with FileLock(client.settings.data / "ocr-dml.lock").acquire(timeout=0):
        pass


@pytest.mark.parametrize("launcher", [False, True])
def test_lease_cancellation_terminates_the_owned_process_tree(child, launcher):
    client, image, _ = child(
        "import subprocess\nline=sys.stdin.readline()\n"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\n"
        "Path(__file__).with_suffix('.pid').write_text(str(p.pid))\ntime.sleep(60)\n",
        launcher=launcher,
    )
    marker = client.settings.data / "child.pid"
    observed = []

    def ensure():
        if marker.exists():
            # Allow one resource observation to capture the descendant before
            # the next callback invalidates the lease.
            observed.append(1)
            if len(observed) >= 2:
                raise RuntimeError("lease cancelled")

    with pytest.raises(RuntimeError, match="lease cancelled"):
        client.recognize(image, ensure)
    assert client.process is None
    pid = int(marker.read_text())
    assert not psutil.pid_exists(pid)


def test_waiting_for_other_ocr_can_be_cancelled(child):
    client, image, _ = child("time.sleep(60)\n")
    called = []

    def ensure():
        called.append(1)
        if len(called) > 1:
            raise RuntimeError("lease cancelled")

    with FileLock(client.settings.data / "ocr-dml.lock"):
        with pytest.raises(RuntimeError, match="lease cancelled"):
            client.recognize(image, ensure)
    assert client.process is None


def test_low_system_memory_never_launches_an_ocr_child(child, monkeypatch):
    from types import SimpleNamespace

    client, image, envs = child("time.sleep(60)\n")
    monkeypatch.setattr(ocr_client.psutil, "virtual_memory", lambda: SimpleNamespace(available=100))
    with pytest.raises(MemoryError, match="OCR_PROCESS_MEMORY_LIMIT"):
        client.recognize(image)
    assert client.process is None and not envs


def test_sanitized_child_model_failure_is_preserved_and_releases_lock(child):
    client, image, _ = child(
        "line=sys.stdin.readline()\nprint(json.dumps(dict(error='OCR_LOCAL_MODEL_MISSING')),flush=True)\n"
    )
    with pytest.raises(RuntimeError, match="OCR_LOCAL_MODEL_MISSING"):
        client.recognize(image)
    assert client.process is None
    with FileLock(client.settings.data / "ocr-dml.lock").acquire(timeout=0):
        pass


def test_lease_context_is_reset_even_if_ocr_cleanup_fails(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from videoatlas.media import OCR_ENSURE, MediaParser

    original = OCR_ENSURE.get()
    parser = MediaParser(Settings(_env_file=None, data=tmp_path))

    def fail():
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(parser, "close_ocr", fail)
    with pytest.raises(RuntimeError, match="cleanup failed"):
        parser.parse(Path("source"), {"kind": "SUBTITLE"}, tmp_path, SimpleNamespace(ensure=lambda: None))
    assert OCR_ENSURE.get() is original


def test_provider_and_frame_delivery_change_cache_identity(tmp_path):
    cpu = Settings(_env_file=None, data=tmp_path)
    assert fingerprint(cpu) != fingerprint(cpu.model_copy(update={"ocr_device": "dml"}))
    assert fingerprint(cpu) != fingerprint(cpu.model_copy(update={"ocr_streaming": True}))


def test_parse_releases_ocr_on_pdf_failure_and_resets_lease(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from videoatlas.media import OCR_ENSURE, MediaParser

    closed, checks = [], []
    parser = MediaParser(Settings(_env_file=None, data=tmp_path))
    parser._ocr_client = SimpleNamespace(metadata={"ready": True}, close=lambda: closed.append(1))

    def fail(*args):
        OCR_ENSURE.get()()
        raise RuntimeError("invalid PDF")

    monkeypatch.setattr(parser, "pdf", fail)
    with pytest.raises(RuntimeError, match="invalid PDF"):
        parser.parse(
            Path("source"), {"kind": "PDF"}, tmp_path, SimpleNamespace(ensure=lambda: checks.append(1))
        )
    assert closed == [1] and checks == [1] and parser._ocr_client is None
    OCR_ENSURE.get()()
    assert checks == [1]

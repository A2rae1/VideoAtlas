"""Reproduce real Windows deny-delete readers against old and new checkpoint replacement."""

import ctypes
import hashlib
import json
import os
import subprocess
import threading
import time
import types
from ctypes import wintypes
from pathlib import Path

from videoatlas.files import atomic_json


def main():
    if os.name != "nt":
        raise RuntimeError("Windows sharing probe only")
    root = Path(__file__).resolve().parents[1]
    out = root / ".local/verification/r18-windows-checkpoint.json"
    if out.exists():
        raise ValueError("Preserve evidence")
    work = out.with_suffix(".work")
    work.mkdir(exist_ok=False)
    baseline = subprocess.check_output(["git", "show", "f0b8d52:worker/src/videoatlas/files.py"], cwd=root)
    (work / "baseline.py").write_bytes(baseline)
    old = types.ModuleType("old_checkpoint")
    exec(compile(baseline, "f0b8d52:files.py", "exec"), old.__dict__)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    rows = []
    for name, write in [("before", old.atomic_json), ("after", atomic_json)]:
        target = work / (name + ".json")
        target.write_text('{"sequence":1}', "utf-8")
        handle = kernel.CreateFileW(str(target), 0x80000000, 1, None, 3, 0x80, None)
        assert handle != ctypes.c_void_p(-1).value
        timer = threading.Timer(0.15, lambda h=handle: kernel.CloseHandle(h))
        timer.start()
        begin = time.perf_counter()
        error = None
        try:
            write(target, {"sequence": 2})
        except PermissionError as failure:
            error = {"type": type(failure).__name__, "winerror": failure.winerror}
        finally:
            elapsed = time.perf_counter() - begin
            timer.join(timeout=5)
        rows.append(
            dict(
                method=name,
                seconds=elapsed,
                error=error,
                final=json.loads(target.read_text("utf-8")),
                reader_held_seconds=0.15,
            )
        )
    assert rows[0]["error"] and rows[0]["final"] == {"sequence": 1}
    assert rows[1]["error"] is None and rows[1]["final"] == {"sequence": 2}
    report = dict(scope=__doc__, baseline_sha256=hashlib.sha256(baseline).hexdigest(), runs=rows, passed=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

"""Compare CPU speech pipelines on three saved 45-second windows, without model downloads."""

import argparse
import ctypes
import difflib
import importlib.metadata
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from pathlib import Path

from videoatlas.files import atomic_json

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / ".local/verification/asr-batch-samples"


def peak_memory_mb():
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t)
            for name in (
                "peak",
                "working",
                "paged_peak",
                "paged",
                "nonpaged_peak",
                "nonpaged",
                "pagefile",
                "pagefile_peak",
            )
        ]

    current = ctypes.windll.kernel32.GetCurrentProcess
    current.restype = wintypes.HANDLE
    query = ctypes.windll.psapi.GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    memory = Counters()
    memory.cb = ctypes.sizeof(memory)
    if not query(current(), ctypes.byref(memory), memory.cb):
        raise ctypes.WinError()
    return memory.peak / 1024**2


def child(mode, output, threads):
    atomic_json(output.with_suffix(".pid.json"), {"pid": os.getpid()})
    stopped = threading.Event()

    def guard():
        while not stopped.wait(0.2):
            peak = peak_memory_mb()
            if peak > 2560:
                atomic_json(output, {"state": "MEMORY_LIMIT", "peak_rss_mb": peak})
                os._exit(72)

    monitor = threading.Thread(target=guard, daemon=True)
    monitor.start()
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    (weights,) = (ROOT / ".local/worker/models/asr").glob("*/snapshots/*/model.bin")
    started = time.perf_counter()
    model = WhisperModel(
        str(weights.parent),
        device="cpu",
        compute_type="int8",
        cpu_threads=threads,
        num_workers=1,
        local_files_only=True,
    )
    runner = model if mode == "standard" else BatchedInferencePipeline(model)
    result = {
        "mode": mode,
        "cpu_threads": threads,
        "model_load_seconds": time.perf_counter() - started,
        "windows": [],
    }
    for window in json.loads((SAMPLES / "manifest.json").read_text(encoding="utf-8"))["windows"]:
        started = time.perf_counter()
        options = {
            "beam_size": 3,
            "condition_on_previous_text": False,
            "without_timestamps": False,
            "vad_filter": mode != "standard",
        }
        if mode != "standard":
            options["batch_size"] = 1 if mode == "batch1" else 2
        segments, info = runner.transcribe(str(SAMPLES / (window["name"] + ".wav")), **options)
        first, rows = None, []
        for segment in segments:
            if first is None:
                first = time.perf_counter() - started
            rows.append({"start": segment.start, "end": segment.end, "text": segment.text.strip()})
        result["windows"].append(
            window
            | {
                "elapsed_seconds": time.perf_counter() - started,
                "first_segment_seconds": first,
                "language": info.language,
                "segments": rows,
            }
        )
        result["peak_rss_mb"] = peak_memory_mb()
        atomic_json(output, result)
        print(mode, window["name"], round(result["windows"][-1]["elapsed_seconds"], 2), "seconds", flush=True)
    stopped.set()
    result["state"] = "COMPLETE"
    atomic_json(output, result)


def normalized(text):
    return "".join(c.casefold() for c in text if unicodedata.category(c)[0] in "LN")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--child", type=Path)
    parser.add_argument("--mode", choices=["standard", "batch1", "batch2"])
    parser.add_argument("--threads", type=int, choices=[2, 4], default=2)
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=["standard", "batch1", "batch2"],
        default=["standard", "batch1", "batch2", "standard"],
    )
    args = parser.parse_args()
    if args.child:
        child(args.mode, args.child, args.threads)
        return
    if not args.output:
        parser.error("--output is required")
    manifest = json.loads((SAMPLES / "manifest.json").read_text(encoding="utf-8"))
    report = {
        "source": manifest,
        "scope": f"Windows CPU{args.threads}/int8/beam3; three 45s windows; batch1/2 also change VAD/pipeline from standard; agreement is not WER or human accuracy",
        "faster_whisper_version": importlib.metadata.version("faster-whisper"),
        "runs": [],
    }
    with tempfile.TemporaryDirectory(prefix="atlas-asr-batch-") as temporary:
        for index, mode in enumerate(args.modes):
            output = Path(temporary) / f"run-{index}.json"
            process = subprocess.Popen(
                [
                    sys.executable,
                    __file__,
                    "--child",
                    str(output),
                    "--mode",
                    mode,
                    "--threads",
                    str(args.threads),
                ],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env=os.environ
                | {"HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1", "OMP_NUM_THREADS": "2"},
            )
            try:
                code = process.wait(timeout=240)
            except subprocess.TimeoutExpired:
                pid_file = output.with_suffix(".pid.json")
                if pid_file.exists():
                    os.kill(json.loads(pid_file.read_text(encoding="utf-8"))["pid"], signal.SIGTERM)
                process.kill()
                process.wait(timeout=10)
                raise RuntimeError("Bounded speech benchmark exceeded four minutes per run") from None
            if code:
                raise RuntimeError(f"Speech benchmark failed with exit code {code}")
            report["runs"].append(json.loads(output.read_text(encoding="utf-8")))
            atomic_json(args.output, report)
            print(
                mode,
                f"cpu{args.threads}",
                "completed",
                round(sum(row["elapsed_seconds"] for row in report["runs"][-1]["windows"]), 2),
                "seconds",
                flush=True,
            )
    reference = report["runs"][0]["windows"]
    for run in report["runs"]:
        run["total_seconds"] = sum(row["elapsed_seconds"] for row in run["windows"])
        for original, candidate in zip(reference, run["windows"], strict=True):
            a = normalized("".join(row["text"] for row in original["segments"]))
            b = normalized("".join(row["text"] for row in candidate["segments"]))
            candidate["agreement_with_initial_standard"] = difflib.SequenceMatcher(
                None, a, b, autojunk=False
            ).ratio()
            candidate["max_segment_seconds"] = max(
                (row["end"] - row["start"] for row in candidate["segments"]), default=0
            )
    atomic_json(args.output, report)
    print(
        json.dumps([{k: run[k] for k in ("mode", "total_seconds", "peak_rss_mb")} for run in report["runs"]])
    )


if __name__ == "__main__":
    main()

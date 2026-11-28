"""Run the configured parser on a checksum-bound S3 source in a fresh work directory.

Lease/preview publishing is an explicit local recorder. No job, vector index or
model API is created. Timings must not be presented as end-to-end ingestion.
"""

import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

import psutil
import videoatlas
from videoatlas.config import load
from videoatlas.files import atomic_json
from videoatlas.media import MediaParser, fingerprint
from videoatlas.storage import Storage


def directory_bytes(directory):
    """Sample live decoder/checkpoint files that may be renamed after listing."""
    size = 0
    for path in directory.rglob("*"):
        try:
            info = path.stat()
        except FileNotFoundError:
            # Atomic checkpoint promotion and consumed-frame cleanup are normal.
            continue
        if stat.S_ISREG(info.st_mode):
            size += info.st_size
    return size


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--resume-from", type=Path)
    args = cli.parse_args()
    if args.output.exists():
        raise ValueError("Preserve previous benchmark evidence")
    work = args.output.with_suffix(".work").resolve()
    work.mkdir(parents=True, exist_ok=False)
    os.environ["HF_HUB_OFFLINE"] = "1"
    settings = load()
    harness = Path(__file__).read_bytes()
    (work / "harness.py").write_bytes(harness)
    package = Path(videoatlas.__file__).parent
    compute_files = [
        package / name
        for name in (
            "media.py",
            "storage.py",
            "config.py",
            "files.py",
            "asr_runtime.py",
            "frame_stream.py",
            "ocr_client.py",
            "ocr_process.py",
        )
    ]
    source = json.loads(args.source.read_text(encoding="utf-8-sig"))
    report = {
        "scope": __doc__,
        "harness_sha256": hashlib.sha256(harness).hexdigest(),
        "compute_source_sha256": {p.name: Storage.digest(p) for p in compute_files},
        "hardware": {
            "logical_cpus": psutil.cpu_count(),
            "physical_cpus": psutil.cpu_count(logical=False),
            "total_memory_bytes": psutil.virtual_memory().total,
        },
        "decoder": subprocess.run(
            [settings.ffmpeg, "-version"],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=True,
            timeout=10,
        ).stdout.splitlines()[0],
        "source": source,
        "parser_fingerprint": fingerprint(settings),
        "settings": {
            "asr": settings.asr_model,
            "asr_device": settings.asr_device,
            "asr_compute": "int8_float16" if settings.asr_device == "cuda" else "int8",
            "cpu_threads": settings.asr_cpu_threads,
            "beam_size": settings.asr_beam_size,
            "parallel": settings.media_parallel,
            "ocr_device": settings.ocr_device,
            "ocr_streaming": settings.ocr_streaming,
        },
        "versions": {
            name: importlib.metadata.version(name)
            for name in ("faster-whisper", "ctranslate2", "rapidocr", "onnxruntime")
        },
        "timings": {},
        "previews": [],
        "stages": [],
        "resources": {},
        "provider_calls": 0,
    }
    if args.resume_from:
        prior = args.resume_from.resolve()
        if not prior.is_relative_to((Path(__file__).resolve().parents[1] / ".local/verification").resolve()):
            raise ValueError("Resume only an explicit project benchmark checkpoint")
        before = json.loads(prior.with_suffix(".json").read_text("utf-8"))
        if before["source"] != source or before["parser_fingerprint"] != report["parser_fingerprint"]:
            raise ValueError("Source or parser identity changed")
        copied = {}
        for name in ("asr-progress.json", "ocr-progress.json"):
            checkpoint = prior / name
            if checkpoint.is_file():
                if checkpoint.stat().st_size > 5 * 1024**2:
                    raise ValueError("Oversized checkpoint")
                json.loads(checkpoint.read_text("utf-8"))
                shutil.copyfile(checkpoint, work / name)
                copied[name] = Storage.digest(checkpoint)
        report["resume"] = {"from": str(prior), "checkpoints": copied, "cold_parse": False}
    started = time.perf_counter()
    state_lock, stop = threading.RLock(), threading.Event()

    def save():
        with state_lock:
            atomic_json(args.output, report)

    class Recorder:
        def ensure(self):
            if time.perf_counter() - started > 2400:
                raise TimeoutError("Bounded benchmark exceeded 40 minutes")
            if psutil.virtual_memory().available < 512 * 1024**2:
                raise MemoryError("Benchmark stopped to preserve system memory headroom")

        def progress(self, stage, percent):
            self.ensure()
            with state_lock:
                report["last_progress"] = {
                    "stage": stage,
                    "percent": percent,
                    "elapsed": round(time.perf_counter() - started, 3),
                }
                save()

        def preview(self, spans):
            with state_lock:
                report["previews"].append(
                    {
                        "elapsed": round(time.perf_counter() - started, 3),
                        "count": len(spans),
                        "source": sorted({s["source"] for s in spans}),
                    }
                )
                save()

    parser, recorder = MediaParser(settings), Recorder()
    for name in ("audio", "frames", "ocr"):
        original = getattr(parser, name)

        def timed(*values, _name=name, _original=original, **kwargs):
            begin = time.perf_counter()
            try:
                return _original(*values, **kwargs)
            finally:
                with state_lock:
                    report["stages"].append(
                        {
                            "name": _name,
                            "start": round(begin - started, 3),
                            "seconds": round(time.perf_counter() - begin, 3),
                        }
                    )
                    save()

        setattr(parser, name, timed)

    process = psutil.Process()
    gpu_samples = []

    def monitor():
        while not stop.wait(1):
            rss = 0
            for proc in [process, *process.children(recursive=True)]:
                try:
                    rss += proc.memory_info().rss
                except psutil.Error:
                    pass
            size = directory_bytes(work)
            with state_lock:
                report["resources"]["peak_process_tree_rss_bytes_sampled"] = max(
                    rss, report["resources"].get("peak_process_tree_rss_bytes_sampled", 0)
                )
                report["resources"]["peak_work_bytes_sampled"] = max(
                    size, report["resources"].get("peak_work_bytes_sampled", 0)
                )
            try:
                sample = subprocess.run(
                    [
                        "nvidia-smi",
                        "--query-gpu=memory.used,utilization.gpu",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    check=True,
                )
                values = [int(v.strip()) for v in sample.stdout.splitlines()[0].split(",")]
                gpu_samples.append(values)
            except (OSError, subprocess.SubprocessError, ValueError, IndexError):
                pass

    observer = threading.Thread(target=monitor, daemon=True)
    observer.start()
    save()
    try:
        original = work / "source.bin"
        Storage(settings).download(source["owner"], source, original, recorder.ensure)
        report["timings"]["download_seconds"] = round(time.perf_counter() - started, 3)
        begin = time.perf_counter()
        spans = parser.parse(original, source, work, recorder)
        report["timings"]["parser_seconds"] = round(time.perf_counter() - begin, 3)
        report["span_counts"] = {
            kind: sum(s["source"] == kind for s in spans) for kind in sorted({s["source"] for s in spans})
        }
        atomic_json(work / "spans.json", spans)
        report["spans_sha256"] = Storage.digest(work / "spans.json")
        report["status"] = "SUCCEEDED"
    except Exception as error:
        report["status"] = "FAILED"
        report["error"] = {"type": type(error).__name__, "message": str(error)[:600]}
        raise
    finally:
        stop.set()
        observer.join(timeout=5)
        # Only the transient files created in this new benchmark directory.
        for path in [
            work / "source.bin",
            work / "audio.wav",
            work / "audio.part.wav",
            *work.glob("frames/*.png"),
            *work.glob("frames/*.png.tmp"),
        ]:
            path.unlink(missing_ok=True)
        report["timings"]["total_seconds"] = round(time.perf_counter() - started, 3)
        report["resources"]["retained_work_bytes"] = directory_bytes(work)
        report["frame_stream"] = parser.frame_stats
        report["ocr_metadata"] = parser.ocr_metadata
        if gpu_samples:
            report["resources"]["peak_whole_gpu_used_mib_sampled"] = max(x[0] for x in gpu_samples)
            report["resources"]["gpu_samples"] = len(gpu_samples)
        report["resources"]["gpu_scope"] = (
            "Whole adapter memory, includes desktop and other apps, not process allocation"
        )
        save()


if __name__ == "__main__":
    main()

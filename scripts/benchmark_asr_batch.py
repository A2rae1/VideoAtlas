"""Bounded CPU-only ASR ablation, separate processes and fixed audio/reference hashes.

No API, control task or vector publishing. Published captions are references;
agreement with an older ASR result is not a correctness score.
"""

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

import psutil
from videoatlas.config import load
from videoatlas.files import atomic_json
from videoatlas.media import subtitle_spans


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def words(text):
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower().replace("’", "'"))


def distance(a, b):
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def stop_owned_process(proc):
    """Terminate the benchmark's children too, including the Windows venv launcher."""
    try:
        children = psutil.Process(proc.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    for child in reversed(children):
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    if proc.poll() is None:
        proc.kill()
    psutil.wait_procs(children, timeout=5)
    proc.wait(timeout=10)


def run_one(audio, method, output):
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    settings = load()
    with wave.open(str(audio), "rb") as wav:
        duration = wav.getnframes() / wav.getframerate()
    start = time.perf_counter()
    model = WhisperModel(
        settings.asr_model,
        device="cpu",
        compute_type="int8",
        cpu_threads=settings.asr_cpu_threads,
        num_workers=1,
        download_root=str(settings.data / "models/asr"),
        local_files_only=True,
    )
    loaded = time.perf_counter()
    options = dict(
        beam_size=settings.asr_beam_size,
        condition_on_previous_text=False,
        vad_filter=False,
        without_timestamps=False,
    )
    if method in {"batch2_fixed", "batch2_vad"}:
        # Cover every sample without VAD; never pass clips longer than30 seconds.
        options["batch_size"] = 2
        if method == "batch2_fixed":
            options["clip_timestamps"] = [
                {"start": n, "end": min(duration, n + 30)} for n in range(0, math.ceil(duration), 30)
            ]
        else:
            options["vad_filter"] = True
        engine = BatchedInferencePipeline(model)
    else:
        options["clip_timestamps"] = "0"
        engine = model
    segments, info = engine.transcribe(str(audio), **options)
    values, first = [], None
    for segment in segments:
        if first is None:
            first = time.perf_counter()
        values.append({"start": segment.start, "end": segment.end, "text": segment.text.strip()})
    end = time.perf_counter()
    atomic_json(
        output,
        {
            "method": method,
            "audio_sha256": sha(audio),
            "duration": duration,
            "model": settings.asr_model,
            "threads": settings.asr_cpu_threads,
            "beam_size": settings.asr_beam_size,
            "language": info.language,
            "versions": {p: importlib.metadata.version(p) for p in ("faster-whisper", "ctranslate2")},
            "seconds": {
                "model_init": loaded - start,
                "transcribe": end - loaded,
                "total": end - start,
                "first_segment_with_init": None if first is None else first - start,
            },
            "invalid_times": sum(not (0 <= s["start"] < s["end"] <= duration + 0.05) for s in values),
            "segments": values,
        },
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("plan", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--one", choices=["single", "batch2_fixed", "batch2_vad"])
    args = cli.parse_args()
    if args.output.exists():
        raise ValueError("Preserve previous evidence")
    if args.one:
        run_one(args.plan, args.one, args.output)
        return
    work = args.output.with_suffix(".work")
    work.mkdir(parents=True, exist_ok=False)
    harness = Path(__file__).read_bytes()
    (work / "harness.py").write_bytes(harness)
    root = Path(__file__).resolve().parents[2]
    plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    report = {
        "scope": __doc__,
        "plan_sha256": sha(args.plan),
        "harness_sha256": sha(Path(__file__)),
        "provider_calls": 0,
        "hardware": {"cpus": psutil.cpu_count(), "memory": psutil.virtual_memory().total},
        "limits": {"child_rss_bytes": int(2.5 * 1024**3), "seconds_per_run": 300},
        "cases": [],
    }
    atomic_json(args.output, report)
    for i, case in enumerate(plan["cases"]):
        audio = root / case["audio"]
        assert sha(audio) == case["audio_sha256"], "Changed fixed input"
        entry = {"id": case["id"], "audio_sha256": sha(audio), "runs": {}}
        report["cases"].append(entry)
        methods = list(plan.get("methods", ["single", "batch2_fixed", "batch2_vad"]))
        methods = methods[i % len(methods) :] + methods[: i % len(methods)]
        entry["order"] = methods
        for method in methods:
            target = work / (case["id"] + "-" + method + ".json")
            env = os.environ | {
                "HF_HUB_OFFLINE": "1",
                "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
                "PYTHONUTF8": "1",
                "OMP_NUM_THREADS": "2",
            }
            with target.with_suffix(".log").open("wb") as log:
                proc = subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), str(audio), str(target), "--one", method],
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                begin, peak, reason = time.perf_counter(), 0, None
                try:
                    while proc.poll() is None:
                        try:
                            parent = psutil.Process(proc.pid)
                            rss = 0
                            for child in [parent, *parent.children(recursive=True)]:
                                try:
                                    rss += child.memory_info().rss
                                except psutil.NoSuchProcess:
                                    pass
                            peak = max(peak, rss)
                        except psutil.NoSuchProcess:
                            pass
                        if peak > report["limits"]["child_rss_bytes"]:
                            reason = "memory_limit"
                        if time.perf_counter() - begin > report["limits"]["seconds_per_run"]:
                            reason = "time_limit"
                        if reason:
                            stop_owned_process(proc)
                            break
                        time.sleep(0.2)
                finally:
                    if proc.poll() is None:
                        stop_owned_process(proc)
                    proc.wait(timeout=10)
            run = json.loads(target.read_text("utf-8")) if target.exists() else {}
            run.update(peak_process_tree_rss_sampled=peak, exit_code=proc.returncode, stopped_for=reason)
            if run.get("segments") is not None and case.get("reference"):
                reference = root / case["reference"]
                assert sha(reference) == case["reference_sha256"]
                text = " ".join(s["text"] for s in subtitle_spans(reference))
                text = re.sub(r"\[[^]]*\]|\([^)]*\)", " ", text)
                ref = words(text)
                hyp = words(" ".join(s["text"] for s in run["segments"]))
                edits = distance(ref, hyp)
                run["reference_word_error"] = {
                    "edits": edits,
                    "reference_words": len(ref),
                    "rate": edits / len(ref),
                    "reference_sha256": sha(reference),
                }
            entry["runs"][method] = run
            atomic_json(args.output, report)
            print(case["id"], method, "completed", proc.returncode, flush=True)


if __name__ == "__main__":
    main()

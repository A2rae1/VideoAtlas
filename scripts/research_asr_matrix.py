"""Bounded local backend comparison, identical audio and independently published captions."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import psutil
from benchmark_asr_batch import distance, stop_owned_process, words
from videoatlas.media import subtitle_spans


def main():
    root = Path(__file__).resolve().parents[2]
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--output", type=Path, default=root / "项目八股/审查/2026-11-23/第十七轮/语音后端对照.json"
    )
    cli.add_argument("--case", choices=["captions", "keyboard", "speech", "chinese90"])
    args = cli.parse_args()
    out = args.output
    if out.exists():
        raise ValueError("Preserve evidence")
    plan = root / "项目八股/审查/2026-11-21/第十三轮/语音字幕窗口对照计划.json"
    cases = json.loads(plan.read_text("utf-8-sig"))["cases"]
    if args.case:
        cases = [x for x in cases if x["id"] == args.case]
    report = dict(
        provider_calls=0,
        cases=[],
        scope=__doc__,
        harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        child_sha256=hashlib.sha256(
            Path(__file__).with_name("research_asr_backend.py").read_bytes()
        ).hexdigest(),
        limits=dict(process_tree_rss_bytes=3 * 1024**3, run_seconds=180),
    )
    work = out.with_suffix(".work")
    work.mkdir(exist_ok=False)
    (work / "harness.py").write_bytes(Path(__file__).read_bytes())
    (work / "child.py").write_bytes(Path(__file__).with_name("research_asr_backend.py").read_bytes())
    for i, case in enumerate(cases):
        audio = root / case["audio"]
        assert hashlib.sha256(audio.read_bytes()).hexdigest() == case["audio_sha256"]
        entry = {"id": case["id"], "runs": []}
        report["cases"].append(entry)
        methods = ["whisper-cpu", "whisper-gpu", "sensevoice-cpu"]
        methods = methods[i % 3 :] + methods[: i % 3]
        for engine in methods:
            target = work / (case["id"] + "-" + engine + ".json")
            python = (
                root / "VideoAtlas/.local/experiments/r17/sherpa-env/Scripts/python.exe"
                if engine == "sensevoice-cpu"
                else Path(sys.executable)
            )
            with target.with_suffix(".log").open("wb") as log:
                proc = subprocess.Popen(
                    [
                        str(python),
                        str(Path(__file__).with_name("research_asr_backend.py")),
                        engine,
                        str(audio),
                        str(target),
                    ],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=os.environ | {"PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1"},
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                start, peak, stopped, gpu_samples, last_gpu = time.monotonic(), 0, None, [], 0
                try:
                    while proc.poll() is None:
                        try:
                            parent = psutil.Process(proc.pid)
                            rss = 0
                            for p in [parent, *parent.children(recursive=True)]:
                                try:
                                    rss += p.memory_info().rss
                                except psutil.NoSuchProcess:
                                    pass
                            peak = max(peak, rss)
                        except psutil.NoSuchProcess:
                            pass
                        if peak > report["limits"]["process_tree_rss_bytes"]:
                            stopped = "memory_limit"
                        if time.monotonic() - start > 180:
                            stopped = "timeout"
                        if psutil.virtual_memory().available < 1024**3:
                            stopped = "system_memory_headroom"
                        if time.monotonic() - last_gpu >= 1:
                            try:
                                query = subprocess.run(
                                    [
                                        "nvidia-smi",
                                        "--query-gpu=memory.used,memory.total,utilization.gpu",
                                        "--format=csv,noheader,nounits",
                                    ],
                                    capture_output=True,
                                    text=True,
                                    timeout=5,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                    check=True,
                                )
                                gpu_samples.append(
                                    [int(x.strip()) for x in query.stdout.splitlines()[0].split(",")]
                                )
                            except (OSError, subprocess.SubprocessError, ValueError):
                                pass
                            last_gpu = time.monotonic()
                        if stopped:
                            stop_owned_process(proc)
                            break
                        time.sleep(0.2)
                finally:
                    if proc.poll() is None:
                        stop_owned_process(proc)
            result = json.loads(target.read_text("utf-8")) if target.exists() else {}
            result.update(
                engine=engine,
                peak_tree_rss=peak,
                exit_code=proc.returncode,
                stopped=stopped,
                gpu_global_samples_mib_utilization=gpu_samples,
            )
            if result and case.get("reference") and "text" in result:
                ref = root / case["reference"]
                assert hashlib.sha256(ref.read_bytes()).hexdigest() == case["reference_sha256"]
                text = re.sub(r"\[[^]]*\]|\([^)]*\)", " ", " ".join(x["text"] for x in subtitle_spans(ref)))
                reference = words(text)
                result["wer"] = distance(reference, words(result["text"])) / len(reference)
            entry["runs"].append(result)
            out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
            print(case["id"], engine, result.get("total_seconds"), result.get("wer"), stopped, flush=True)


if __name__ == "__main__":
    main()

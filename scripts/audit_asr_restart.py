"""Kill a real CPU ASR process after its first durable preview, then resume in another process."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from videoatlas.config import Settings
from videoatlas.files import atomic_json
from videoatlas.media import MediaParser

ROOT = Path(__file__).resolve().parents[1]


def child(directory, block_first, threads):
    (model,) = (ROOT / ".local/worker/models/asr").glob("*/snapshots/*/model.bin")
    settings = Settings(_env_file=None, asr_model=str(model.parent), asr_cpu_threads=threads)
    previews = []
    started = time.monotonic()

    def preview(spans):
        previews.append({"elapsed_seconds": time.monotonic() - started, "spans": list(spans)})
        if block_first and len(previews) == 1:
            atomic_json(directory / "interrupt.json", previews[0] | {"worker_pid": os.getpid()})
            time.sleep(90)

    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *_: None, preview=preview)
    result = MediaParser(settings).audio(ROOT / ".local/fixtures/cache.mp4", directory, lease, 32.24)
    atomic_json(directory / "parsed.json", {"spans": result, "previews": previews})


def execute(directory, *, interrupt=False, threads=2):
    arguments = [sys.executable, __file__, "--child", str(directory), "--threads", str(threads)]
    if interrupt:
        arguments.append("--interrupt")
    env = os.environ | {"HF_HUB_OFFLINE": "1"}
    with subprocess.Popen(
        arguments, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
    ) as process:
        try:
            if not interrupt:
                if process.wait(timeout=150):
                    raise RuntimeError("Transcriber failed")
                return json.loads((directory / "parsed.json").read_text(encoding="utf-8"))
            deadline = time.monotonic() + 100
            marker = directory / "interrupt.json"
            while not marker.exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Transcriber did not reach its durable checkpoint")
                time.sleep(0.15)
            interrupted = json.loads(marker.read_text(encoding="utf-8"))
            worker_pid = interrupted.pop("worker_pid")
            if worker_pid == process.pid:
                process.kill()
            else:
                import signal

                os.kill(worker_pid, signal.SIGTERM)
            process.wait(timeout=10)
            return interrupted
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--child", type=Path)
    parser.add_argument("--interrupt", action="store_true")
    parser.add_argument("--threads", type=int, choices=[2, 4], default=2)
    args = parser.parse_args()
    if args.child:
        child(args.child, args.interrupt, args.threads)
        return
    if not args.output:
        parser.error("--output is required")
    with tempfile.TemporaryDirectory(prefix="atlas-asr-restart-") as temp:
        baseline_dir, restart_dir = (Path(temp) / name for name in ("baseline", "restart"))
        baseline_dir.mkdir()
        restart_dir.mkdir()
        baseline = execute(baseline_dir, threads=args.threads)
        shutil.copyfile(baseline_dir / "audio.wav", restart_dir / "audio.wav")
        interrupted = execute(restart_dir, interrupt=True, threads=args.threads)
        resumed = execute(restart_dir, threads=args.threads)
        before, after = baseline["spans"], resumed["spans"]
        checks = {
            "checkpoint_replayed_first": resumed["previews"][0]["spans"] == interrupted["spans"],
            "same_initial_checkpoint": before[: len(interrupted["spans"])] == interrupted["spans"],
            "no_overlap": all(a["end_ms"] <= b["start_ms"] for a, b in zip(after, after[1:], strict=False)),
            "continuous_ids": [row["id"] for row in after] == [f"a{i:05}" for i in range(len(after))],
            "near_final_timestamp": abs(after[-1]["end_ms"] - before[-1]["end_ms"]) <= 1000,
            "exact_transcript": "".join(s["text"] for s in before) == "".join(s["text"] for s in after),
        }
        atomic_json(
            args.output,
            {
                "cpu_threads": args.threads,
                "checks": checks,
                "interrupted": interrupted,
                "baseline": baseline,
                "resumed": resumed,
            },
        )
        print(json.dumps(checks))
        assert all(value for key, value in checks.items() if key != "exact_transcript")


if __name__ == "__main__":
    main()

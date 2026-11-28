"""Offline CPU parser timing on an authored fixture; never opens app DB or model API."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from videoatlas.config import Settings
from videoatlas.media import MediaParser


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--video", type=Path)
    args.add_argument("--output", default="optimization-audit-media.json")
    options = args.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    root = Path(__file__).resolve().parents[1]
    video = options.video or root / ".local/fixtures/cache.mp4"
    models = list((root / ".local/worker/models/asr").glob("*/snapshots/*/model.bin"))
    if len(models) != 1:
        raise RuntimeError("Expected exactly one already-downloaded ASR model; no download allowed")
    settings = Settings(_env_file=None, data=root / ".local/worker", asr_model=str(models[0].parent))
    steps, progress = [], []
    started = time.perf_counter()

    class MeasuredParser(MediaParser):
        def audio(self, *args):
            begin = time.perf_counter()
            result = super().audio(*args)
            steps.append({"stage": "audio_extract_asr", "start_s": begin-started, "elapsed_s": time.perf_counter()-begin})
            return result

        def ocr(self, *args):
            begin = time.perf_counter()
            result = super().ocr(*args)
            steps.append({"stage": "ocr", "start_s": begin-started, "elapsed_s": time.perf_counter()-begin})
            return result

    metadata = json.loads(subprocess.run(
        [settings.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video)],
        check=True, capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout)
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda stage, percent: progress.append(
        {"stage": stage, "percent": percent, "elapsed_s": time.perf_counter()-started}))
    error = None
    spans = []
    with tempfile.TemporaryDirectory(prefix="videoatlas-audit-") as directory:
        try:
            spans = MeasuredParser(settings).video(video, Path(directory), lease)
        except Exception as failure:  # noqa: BLE001 - preserve the measured failure in audit evidence
            error = {"type": type(failure).__name__, "message": str(failure)[-1200:]}
    elapsed = time.perf_counter()-started
    report = {
        "checked": datetime.now().astimezone().isoformat(),
        "scope": "user-selected real video" if options.video else "authored Chinese TTS/static-slide fixture",
        "execution": "CPU parser only; fresh transient parse directory; cached weights; no app data restored",
        "fixture_sha256": hashlib.sha256(video.read_bytes()).hexdigest(),
        "duration_seconds": float(metadata["format"]["duration"]),
        "elapsed_seconds": elapsed, "steps": steps, "progress": progress,
        "status": "failed" if error else "completed", "error": error,
        "span_counts": dict(Counter(s["source"] for s in spans)),
        "provider_calls": 0, "limits": "no Qdrant/index/Agent/S3/HTTP; not a DoVideoAI comparison; not a capacity or semantic quality benchmark",
    }
    target = root / ".local/verification" / Path(options.output).name
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

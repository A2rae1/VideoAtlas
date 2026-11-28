"""Compare the actual parallel ASR/OCR parser with two/four CPU speech threads."""

import argparse
import hashlib
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from audit_asr_batch import peak_memory_mb
from videoatlas.config import Settings
from videoatlas.files import atomic_json
from videoatlas.media import MediaParser


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = root / ".local/fixtures/cache.mp4"
    (model,) = (root / ".local/worker/models/asr").glob("*/snapshots/*/model.bin")
    report = {
        "scope": "32.24s fixture; real parallel FFmpeg/ASR/OCR parser, local preview callbacks; excludes upload, HTTP, DB and embedding",
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "runs": [],
    }
    with tempfile.TemporaryDirectory(prefix="atlas-media-threads-") as directory:
        for index, threads in enumerate((2, 4, 4, 2)):
            target = Path(directory) / str(index)
            target.mkdir()
            previews = []
            settings = Settings(_env_file=None, asr_model=str(model.parent), asr_cpu_threads=threads)
            media = MediaParser(settings)
            started = time.perf_counter()

            def preview(rows, previews=previews, started=started):
                if rows:
                    previews.append({"seconds": time.perf_counter() - started, "source": rows[0]["source"]})

            lease = SimpleNamespace(ensure=lambda: None, progress=lambda *_: None, preview=preview)
            spans = media.video(source, target, lease)
            elapsed = time.perf_counter() - started
            report["runs"].append(
                {
                    "threads": threads,
                    "elapsed_seconds": elapsed,
                    "previews": previews,
                    "spans": spans,
                    "peak_process_rss_mb": peak_memory_mb(),
                }
            )
            atomic_json(args.output, report)
            print("CPU", threads, "parser_seconds", round(elapsed, 2), "spans", len(spans), flush=True)
            if peak_memory_mb() > 2560:
                raise MemoryError("Bounded parser experiment exceeded its resource allowance")
            del media
    original = report["runs"][0]["spans"]
    for run in report["runs"]:
        run["same_spans_as_initial_cpu2"] = run["spans"] == original
    atomic_json(args.output, report)


if __name__ == "__main__":
    main()

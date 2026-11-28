"""Compare production audio parsing devices with a separately scored, published transcript."""

import argparse
import hashlib
import json
import os
import re
import shutil
import time
import wave
from pathlib import Path
from types import SimpleNamespace

from benchmark_asr_batch import distance
from videoatlas.config import load
from videoatlas.media import MediaParser, fingerprint


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("audio", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--transcript", type=Path, required=True)
    cli.add_argument("--key", required=True)
    args = cli.parse_args()
    if args.output.exists():
        raise ValueError("Preserve evidence")
    with wave.open(str(args.audio), "rb") as wav:
        assert wav.getnchannels() == 1 and wav.getsampwidth() == 2
        duration = wav.getnframes() / wav.getframerate()
    assert 0 < duration <= 120
    work = args.output.with_suffix(".work")
    work.mkdir(exist_ok=False)
    (work / "harness.py").write_bytes(Path(__file__).read_bytes())
    settings = load()
    os.environ["HF_HUB_OFFLINE"] = "1"
    results = []
    for device in ("cpu", "cuda"):
        folder = work / device
        folder.mkdir()
        shutil.copyfile(args.audio, folder / "audio.wav")
        begin = time.perf_counter()

        def ensure(started=begin):
            if time.perf_counter() - started > 120:
                raise TimeoutError("Short input exceeded bounded parsing duration")

        parser = MediaParser(settings.model_copy(update={"asr_device": device}))
        spans = parser.audio(
            args.audio,
            folder,
            SimpleNamespace(ensure=ensure, progress=lambda *x: None, preview=lambda *x: None),
            duration,
        )
        results.append(
            dict(
                device=device,
                seconds=time.perf_counter() - begin,
                spans=spans,
                text=" ".join(x["text"] for x in spans),
                parser_fingerprint=fingerprint(parser.settings),
            )
        )
    # The published transcript is loaded only after inference on both devices.
    line = next(x for x in args.transcript.read_text("utf-8").splitlines() if x.split()[0] == args.key)
    reference = line.split(maxsplit=1)[1]
    def normalize(text):
        return re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", text.lower())
    ref = normalize(reference)
    for result in results:
        result["character_error_rate"] = distance(ref, normalize(result["text"])) / len(ref)
    report = dict(
        scope=__doc__,
        audio_sha256=hashlib.sha256(args.audio.read_bytes()).hexdigest(),
        reference_sha256=hashlib.sha256(args.transcript.read_bytes()).hexdigest(),
        reference=reference,
        duration_seconds=duration,
        runs=results,
        provider_calls=0,
    )
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

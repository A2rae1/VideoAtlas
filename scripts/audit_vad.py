"""Compare the original and VAD-enabled ASR paths on the same local audio fixture."""

import argparse
import hashlib
import json
import os
import tempfile
import time
import wave
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
from unittest.mock import patch

from faster_whisper import WhisperModel
from videoatlas.config import Settings
from videoatlas.media import MediaParser


def measure(source, model, *, vad, duration):
    settings = Settings(_env_file=None, asr_model=str(model))
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *_: None, preview=lambda _: None)
    transcribe = WhisperModel.transcribe

    def candidate(engine, audio, **options):
        if vad:
            options.update(vad_filter=True, clip_timestamps="0")
        return transcribe(engine, audio, **options)

    with tempfile.TemporaryDirectory(prefix="videoatlas-vad-") as temp:
        directory = Path(temp)
        copyfile(source, directory / "audio.wav")
        start = time.perf_counter()
        with patch.object(WhisperModel, "transcribe", candidate):
            spans = MediaParser(settings).audio(source, directory, lease, duration)
        return {"vad": vad, "elapsed_seconds": time.perf_counter() - start, "spans": spans}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    root = Path(__file__).resolve().parents[1]
    (model,) = (root / ".local/worker/models/asr").glob("*/snapshots/*/model.bin")
    fixture = root / ".local/fixtures/cache.wav"
    with tempfile.TemporaryDirectory(prefix="videoatlas-vad-fixture-") as temp:
        source = Path(temp) / "sample.wav"
        with wave.open(str(fixture), "rb") as original, wave.open(str(source), "wb") as sample:
            sample.setparams(original.getparams())
            speech = original.readframes(original.getnframes())
            sample.writeframes(speech)
            sample.writeframes(
                b"\0" * (36 * original.getframerate() * original.getsampwidth() * original.getnchannels())
            )
            sample.writeframes(speech)
        with wave.open(str(source), "rb") as audio:
            duration = audio.getnframes() / audio.getframerate()
        results = [
            measure(source, model.parent, vad=vad, duration=duration) for vad in (False, True, True, False)
        ]
        report = {
            "audio_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "duration_seconds": duration,
            "silence_seconds": 36,
            "settings": "small / CPU int8 / 2 threads / beam 3",
            "results": results,
        }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

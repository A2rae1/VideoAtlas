"""Isolated CPU/GPU/backend probe; no uploads, model API or index publication."""

import argparse
import hashlib
import json
import os
import time
import wave
from pathlib import Path


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("engine", choices=["whisper-cpu", "whisper-gpu", "sensevoice-cpu"])
    cli.add_argument("audio", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--threads", type=int, default=4)
    cli.add_argument("--cuda-libraries", type=Path)
    args = cli.parse_args()
    if args.output.exists() or not 1 <= args.threads <= 4:
        raise ValueError("Require fresh output and bounded thread count")
    root = Path(__file__).resolve().parents[1]
    begin = time.perf_counter()
    os.environ["HF_HUB_OFFLINE"] = "1"
    with wave.open(str(args.audio), "rb") as wav:
        assert wav.getsampwidth() == 2 and wav.getnchannels() == 1
        rate = wav.getframerate()
        duration = wav.getnframes() / rate
        samples = wav.readframes(wav.getnframes())
    assert 0 < duration <= 120
    if args.engine == "sensevoice-cpu":
        import numpy as np
        import sherpa_onnx

        modeldir = root / ".local/experiments/r17/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
        model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(modeldir / "model.int8.onnx"),
            tokens=str(modeldir / "tokens.txt"),
            num_threads=args.threads,
            language="auto",
            use_itn=True,
            provider="cpu",
        )
        initialized = time.perf_counter()
        stream = model.create_stream()
        stream.accept_waveform(rate, np.frombuffer(samples, dtype=np.int16).astype(np.float32) / 32768)
        model.decode_stream(stream)
        result = stream.result
        text, tokens, times = result.text, list(result.tokens), list(result.timestamps)
        data = {"text": text, "tokens": tokens, "timestamps": times, "language": result.lang}
    else:
        handles = []
        if args.engine == "whisper-gpu":
            runtime = args.cuda_libraries or root / ".local/gpu-runtime"
            if not runtime.exists() and args.cuda_libraries is None:
                runtime = root / ".local/experiments/r17/cuda-runtime"
            dlls = [*runtime.rglob("cublas64_12.dll"), *runtime.rglob("cudnn_graph64_9.dll")]
            assert len(dlls) == 2, "GPU runtime not ready"
            for folder in sorted({x.parent for x in dlls}):
                handles.append(os.add_dll_directory(str(folder)))
                os.environ["PATH"] = str(folder) + os.pathsep + os.environ["PATH"]
        from faster_whisper import WhisperModel

        model = WhisperModel(
            "small",
            device="cuda" if args.engine == "whisper-gpu" else "cpu",
            compute_type="int8_float16" if args.engine == "whisper-gpu" else "int8",
            cpu_threads=args.threads,
            num_workers=1,
            download_root=str(root / ".local/worker/models/asr"),
            local_files_only=True,
        )
        initialized = time.perf_counter()
        segments, info = model.transcribe(
            str(args.audio),
            beam_size=3,
            condition_on_previous_text=False,
            vad_filter=False,
            clip_timestamps="0",
        )
        values = [{"start": s.start, "end": s.end, "text": s.text.strip()} for s in segments]
        data = {
            "text": " ".join(s["text"] for s in values),
            "segments": values,
            "language": info.language,
            "actual_compute_type": model.model.compute_type,
        }
    end = time.perf_counter()
    data.update(
        engine=args.engine,
        audio_sha256=hashlib.sha256(args.audio.read_bytes()).hexdigest(),
        duration_seconds=duration,
        threads=args.threads,
        model_init_seconds=round(initialized - begin, 4),
        inference_seconds=round(end - initialized, 4),
        total_seconds=round(end - begin, 4),
        scope=__doc__,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    print(args.engine, round(end - begin, 3), flush=True)


if __name__ == "__main__":
    main()

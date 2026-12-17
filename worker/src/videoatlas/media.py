import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from contextvars import ContextVar, copy_context
from pathlib import Path

from PIL import Image

from .asr_runtime import admission, compute_type
from .config import Settings
from .files import atomic_json
from .frame_stream import frames as stream_frames
from .ocr_client import OcrClient
from .telemetry import span

SAFE_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,ogg,mp3,aac,wav,flac"
OCR_ENSURE = ContextVar("ocr_ensure", default=lambda: None)


class MediaInputError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(code + ": " + message)


class MediaProcessError(RuntimeError):
    """The decoder exited unsuccessfully (distinct from timeout or lease loss)."""


def media_input(path: Path) -> list[str]:
    # Uploaded playlists must not turn local decoding into network/file discovery.
    return ["-protocol_whitelist", "file,pipe", "-format_whitelist", SAFE_FORMATS, "-i", str(path)]


def fingerprint(settings: Settings) -> str:
    values = {
        "pipeline": 3,
        "asr": settings.asr_model,
        "asr_device": settings.asr_device,
        "asr_compute": compute_type(settings),
        "asr_engine": "faster-whisper@"
        + importlib.metadata.version("faster-whisper")
        + "/ctranslate2@"
        + importlib.metadata.version("ctranslate2"),
        "ocr": importlib.metadata.version("rapidocr"),
        "beam_size": settings.asr_beam_size,
        "ffmpeg_strategy": "single-decode-scene-and-interval-30s",
    }
    if settings.ocr_streaming:
        values["frame_delivery"] = "atomic-stream-v1/time-and-pixels"
    if settings.ocr_device == "dml":
        values["ocr_provider"] = "DmlExecutionProvider/onnxruntime@1.24.4/PP-OCRv6_rec_small"
        values["ocr_dml_device"] = settings.ocr_dml_device
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:24]


def run_process(args: list[str], ensure: Callable, timeout: float = 180) -> str:
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            args,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        started = time.monotonic()
        try:
            while process.poll() is None:
                ensure()
                if time.monotonic() - started > timeout or output.tell() > 2_000_000:
                    raise TimeoutError("Media step exceeded execution limit")
                time.sleep(0.2)
            ensure()
            output.seek(0)
            text = output.read(2_000_000).decode("utf-8", errors="replace")
            if process.returncode:
                raise MediaProcessError("Media process failed: " + text[-1000:])
            return text
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def subtitle_spans(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    pattern = r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})[^\n]*\n(.*?)(?=\n\s*\n|\Z)"
    result = []
    for index, match in enumerate(re.finditer(pattern, text, re.DOTALL)):
        values = match.groups()
        start = ((int(values[0] or 0) * 60 + int(values[1])) * 60 + int(values[2])) * 1000 + int(values[3])
        end = ((int(values[4] or 0) * 60 + int(values[5])) * 60 + int(values[6])) * 1000 + int(values[7])
        content = re.sub("<[^>]+>", "", values[8]).strip()
        if content and 0 <= start < end <= 7_200_000:
            result.append(
                {
                    "id": f"s{index:05}",
                    "text": content,
                    "start_ms": start,
                    "end_ms": end,
                    "source": "SUBTITLE",
                }
            )
    if not result:
        raise ValueError("No valid timestamped subtitle content")
    return result


def timed_process(stage: str, args: list[str], ensure: Callable) -> str:
    with span(stage):
        return run_process(args, ensure)


class MediaParser:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._asr = None
        self._ocr = None
        self._ocr_client = None
        self.ocr_metadata = {}
        self.frame_stats = {}

    def ocr(self, path: Path) -> str:
        with span("media.ocr.frame", ocr_device=self.settings.ocr_device):
            return self._ocr_frame(path)

    def _ocr_frame(self, path: Path) -> str:
        if self.settings.ocr_device == "dml":
            if self._ocr_client is None:
                self._ocr_client = OcrClient(self.settings)
            return self._ocr_client.recognize(path, OCR_ENSURE.get())
        if self._ocr is None:
            from rapidocr import RapidOCR

            self._ocr = RapidOCR(
                params={
                    "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                }
            )
        result = self._ocr(str(path))
        texts = result.txts if result.txts is not None else []
        scores = result.scores if result.scores is not None else []
        return "\n".join(text for text, score in zip(texts, scores, strict=True) if score >= 0.55)

    def parse(self, source: Path, asset: dict, directory: Path, lease) -> list[dict]:
        token = OCR_ENSURE.set(lease.ensure)
        try:
            return self._parse(source, asset, directory, lease)
        finally:
            try:
                self.close_ocr()
            finally:
                OCR_ENSURE.reset(token)

    def close_ocr(self):
        if self._ocr_client:
            self.ocr_metadata = dict(self._ocr_client.metadata)
            self._ocr_client.close()
            self._ocr_client = None

    def _parse(self, source: Path, asset: dict, directory: Path, lease) -> list[dict]:
        if asset["kind"] == "SUBTITLE":
            return subtitle_spans(source)
        if asset["kind"] == "PDF":
            return self.pdf(source, directory, lease)
        return self.video(source, directory, lease)

    def video(self, source: Path, directory: Path, lease) -> list[dict]:
        settings = self.settings
        try:
            info = json.loads(
                run_process(
                    [
                        settings.ffprobe,
                        "-v",
                        "error",
                        "-show_entries",
                        "format=duration:stream=codec_type,width,height",
                        "-of",
                        "json",
                        *media_input(source),
                    ],
                    lease.ensure,
                    30,
                )
            )
        except (MediaProcessError, json.JSONDecodeError) as error:
            raise MediaInputError(
                "INVALID_VIDEO", "无法读取视频，请检查文件是否完整、格式是否受支持"
            ) from error
        duration = float(info["format"]["duration"])
        if not 0 < duration <= settings.max_duration_seconds:
            raise ValueError("Video duration exceeds configured limit")
        streams = info.get("streams", [])
        if not any(stream.get("codec_type") == "video" for stream in streams):
            raise MediaInputError("NO_VIDEO_STREAM", "文件只有音轨，请上传包含画面的视频")
        if any(
            int(stream.get("width") or 0) > 8192 or int(stream.get("height") or 0) > 8192
            for stream in streams
        ):
            raise ValueError("Video dimensions exceed decoding limit")
        has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
        cancelled, state_lock = threading.Event(), threading.Lock()
        progress = {"audio": 0.0 if has_audio else 1.0, "frames": 0.0}
        last_update = [0.0]

        class Branch:
            def __init__(self, name):
                self.name = name

            def ensure(self):
                lease.ensure()
                if cancelled.is_set():
                    raise RuntimeError("MEDIA_PIPELINE_CANCELLED")

            def progress(self, stage, percent):
                self.ensure()
                with state_lock:
                    progress[self.name] = max(progress[self.name], min(1.0, percent / 100))
                    now = time.monotonic()
                    if now - last_update[0] >= 1 or percent == 100:
                        value = int(10 + 55 * (0.75 * progress["audio"] + 0.25 * progress["frames"]))
                        lease.progress(stage, value)
                        last_update[0] = now

            def preview(self, spans):
                self.ensure()
                publish = getattr(lease, "preview", None)
                if publish:
                    publish(spans)

        audio_lease, frame_lease = Branch("audio"), Branch("frames")
        if not settings.media_parallel or not has_audio:
            result = self.audio(source, directory, audio_lease, duration) if has_audio else []
            result += self.frames(source, directory, frame_lease, duration)
        else:
            result = []
            with ThreadPoolExecutor(2, thread_name_prefix="media-stage") as pool:
                pending = {
                    pool.submit(copy_context().run, self.audio, source, directory, audio_lease, duration),
                    pool.submit(copy_context().run, self.frames, source, directory, frame_lease, duration),
                }
                try:
                    while pending:
                        lease.ensure()
                        completed, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                        for future in completed:
                            result.extend(future.result())
                finally:
                    cancelled.set()
        # A validated video can contain useful pixels without speech or text.
        # Do not fabricate OCR/transcript spans to make it searchable.
        return sorted(result, key=lambda x: (x["start_ms"], x["id"]))

    def frames(self, source: Path, directory: Path, lease, duration: float) -> list[dict]:
        token = OCR_ENSURE.set(lease.ensure)
        try:
            with span("media.frames_branch", streaming=self.settings.ocr_streaming):
                if self.settings.ocr_streaming:
                    return self._stream_frames(source, directory, lease, duration)
                return self._batch_frames(source, directory, lease, duration)
        finally:
            try:
                self.close_ocr()
            finally:
                OCR_ENSURE.reset(token)

    def _stream_frames(self, source: Path, directory: Path, lease, duration: float) -> list[dict]:
        settings = self.settings
        lease.progress("提取并识别关键画面", 0)
        frames = directory / "frames"
        frames.mkdir(exist_ok=True)
        # A prior interrupted extraction must not look like a newly published
        # frame. The caller holds the content-cache write lock.
        for branch in ("interval", "scene"):
            for old in [*frames.glob(branch + "-*.png"), *frames.glob(branch + "-*.png.tmp")]:
                old.unlink(missing_ok=True)
        interval = max(30, duration / 80)
        args = [
            settings.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "info",
            "-y",
            "-threads",
            "2",
            "-filter_complex_threads",
            "2",
            *media_input(source),
            "-filter_complex",
            f"[0:v]split=2[regular][scenes];[regular]select='isnan(prev_selected_t)+gte(t-prev_selected_t,{interval})',showinfo@interval,scale=1280:1280:force_original_aspect_ratio=decrease[interval];[scenes]select='eq(n,0)+gt(scene,0.3)',showinfo@scene,scale=1280:1280:force_original_aspect_ratio=decrease[scene]",
        ]
        for name in ("interval", "scene"):
            args.extend(
                [
                    "-map",
                    f"[{name}]",
                    "-fps_mode",
                    "vfr",
                    "-frames:v",
                    "80",
                    "-atomic_writing",
                    "1",
                    str(frames / (name + "-%04d.png")),
                ]
            )
        cache_file = directory / "ocr-progress.json"
        cache = json.loads(cache_file.read_text("utf-8")) if cache_file.exists() else {}
        results, state = {}, {}
        self.frame_stats = state
        with closing(stream_frames(args, frames, lease.ensure, duration, stats=state)) as produced:
            for frame in produced:
                lease.ensure()
                with Image.open(frame.path) as image:
                    digest = hashlib.sha256(
                        str(image.size).encode() + image.convert("RGB").tobytes()
                    ).hexdigest()
                content = cache.get(digest)
                if content is None:
                    content = self.ocr(frame.path)
                    cache[digest] = content
                    atomic_json(cache_file, cache)
                start = int(frame.seconds * 1000)
                key = (start, digest)
                if content and key not in results:
                    # Stable across branch scheduling, retries and duplicate
                    # pixels revisiting at a different point in the timeline.
                    span = dict(
                        id=f"o{start:010d}-{digest[:24]}",
                        text=content,
                        start_ms=start,
                        end_ms=min(int(duration * 1000), start + int(interval * 1000)),
                        source="OCR",
                    )
                    results[key] = span
                    lease.preview([span])
                frame.path.unlink(missing_ok=True)
                lease.progress(
                    f"识别画面文字 {state.get('emitted', 0)} 帧", min(99, len(results) * 100 // 160)
                )
        lease.ensure()
        lease.progress("画面文字识别完成", 100)
        return sorted(results.values(), key=lambda row: (row["start_ms"], row["id"]))

    def _batch_frames(self, source: Path, directory: Path, lease, duration: float) -> list[dict]:
        settings = self.settings
        lease.progress("提取课件与关键画面", 0)
        frames = directory / "frames"
        frames.mkdir(exist_ok=True)
        interval = max(30, duration / 80)
        frame_log = timed_process(
            "media.frame_extract",
            [
                settings.ffmpeg,
                "-hide_banner",
                "-loglevel",
                "info",
                "-y",
                "-threads",
                "2",
                "-filter_complex_threads",
                "2",
                *media_input(source),
                "-filter_complex",
                f"[0:v]split=2[regular][scenes];[regular]select='isnan(prev_selected_t)+gte(t-prev_selected_t,{interval})',showinfo@interval,scale=1280:1280:force_original_aspect_ratio=decrease[interval];[scenes]select='eq(n,0)+gt(scene,0.3)',showinfo@scene,scale=1280:1280:force_original_aspect_ratio=decrease[scene]",
                "-map",
                "[interval]",
                "-fps_mode",
                "vfr",
                "-frames:v",
                "80",
                str(frames / "interval-%04d.png"),
                "-map",
                "[scene]",
                "-fps_mode",
                "vfr",
                "-frames:v",
                "80",
                str(frames / "scene-%04d.png"),
            ],
            lease.ensure,
        )
        times = [float(x) for x in re.findall(r"showinfo@scene[^\n]*pts_time:\s*([\d.]+)", frame_log)]
        interval_times = [
            float(x) for x in re.findall(r"showinfo@interval[^\n]*pts_time:\s*([\d.]+)", frame_log)
        ]
        # Decoder lookahead can report one extra frame after the output frame limit.
        candidates = list(zip(sorted(frames.glob("interval-*.png")), interval_times, strict=False))
        candidates += list(zip(sorted(frames.glob("scene-*.png")), times, strict=False))
        seen = set()
        result = []
        cache_file = directory / "ocr-progress.json"
        cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
        for index, (path, seconds) in enumerate(sorted(candidates, key=lambda item: item[1])):
            lease.ensure()
            with Image.open(path) as image:
                digest = hashlib.sha256(image.convert("RGB").tobytes()).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            content = cache.get(digest)
            if content is None:
                content = self.ocr(path)
                cache[digest] = content
                atomic_json(cache_file, cache)
            if content:
                start = int(seconds * 1000)
                result.append(
                    {
                        "id": f"o{index:05}",
                        "text": content,
                        "start_ms": start,
                        "end_ms": min(int(duration * 1000), start + int(interval * 1000)),
                        "source": "OCR",
                    }
                )
                lease.preview([result[-1]])
            lease.progress(
                f"识别画面文字 {index + 1}/{len(candidates)}",
                int(100 * (index + 1) / max(1, len(candidates))),
            )
        lease.progress("画面文字识别完成", 100)
        return result

    def audio(self, source: Path, directory: Path, lease, duration: float) -> list[dict]:
        with (
            span("media.audio_branch", asr_device=self.settings.asr_device),
            admission(self.settings, lease.ensure),
        ):
            return self._audio(source, directory, lease, duration)

    def _audio(self, source: Path, directory: Path, lease, duration: float) -> list[dict]:
        settings = self.settings
        lease.progress("提取音轨", 0)
        wav = directory / "audio.wav"
        if not wav.exists() or wav.stat().st_size < 44:
            temporary = directory / "audio.part.wav"
            timed_process(
                "media.audio_extract",
                [
                    settings.ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    *media_input(source),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    str(temporary),
                ],
                lease.ensure,
            )
            lease.ensure()
            os.replace(temporary, wav)
        with span("media.asr", asr_device=settings.asr_device):
            return self._transcribe(wav, directory, lease, duration)

    def _transcribe(self, wav: Path, directory: Path, lease, duration: float) -> list[dict]:
        settings = self.settings
        lease.progress("识别视频语音", 1)
        partial = directory / "asr-progress.json"
        try:
            checkpoint = json.loads(partial.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            checkpoint = {}
        # Earlier checkpoints stored the last utterance end but not the decoder window.
        # Rebuild those partial audio results once while retaining the extracted audio and OCR cache.
        if not isinstance(checkpoint, dict):
            checkpoint = {}
        saved = checkpoint.get("spans", [])
        if checkpoint.get("complete") is True:
            lease.preview(saved)
            lease.progress("语音识别完成", 100)
            return saved
        window = checkpoint.get("restart_frame", 0)
        committed = checkpoint.get("committed", 0)
        result = saved[:committed]
        # A reclaimed job has a new generation and cannot display the old preview rows.
        if result:
            lease.preview(result)
        if self._asr is None:
            from faster_whisper import WhisperModel

            self._asr = WhisperModel(
                settings.asr_model,
                device=settings.asr_device,
                compute_type=compute_type(settings),
                cpu_threads=settings.asr_cpu_threads,
                num_workers=1,
                download_root=str(settings.data / "models/asr"),
                local_files_only=True,
            )
        last_preview, preview_start = time.monotonic(), len(result)
        try:
            segments, info = self._asr.transcribe(
                str(wav),
                beam_size=settings.asr_beam_size,
                vad_filter=False,
                condition_on_previous_text=False,
                clip_timestamps=str(window / self._asr.frames_per_second) if window else "0",
                language=checkpoint.get("language"),
            )
            for segment in segments:
                lease.ensure()
                content = segment.text.strip()
                start_ms = int(segment.start * 1000)
                end_ms = min(int(duration * 1000), int(segment.end * 1000))
                if not content or end_ms <= start_ms:
                    continue
                if segment.seek != window:
                    # A new seek proves the preceding decoder window was consumed in full.
                    window, committed = segment.seek, len(result)
                result.append(
                    {
                        "id": f"a{len(result):05}",
                        "text": content,
                        "start_ms": start_ms,
                        "end_ms": end_ms,
                        "source": "ASR",
                    }
                )
                lease.progress(
                    f"语音已识别 {segment.end / 60:.1f}/{duration / 60:.1f} 分钟",
                    int(100 * segment.end / duration),
                )
                if (
                    len(result) == 1
                    or len(result) - preview_start >= 8
                    or time.monotonic() - last_preview >= 10
                ):
                    atomic_json(
                        partial,
                        {
                            "spans": result,
                            "restart_frame": window,
                            "committed": committed,
                            "language": info.language,
                        },
                    )
                    lease.preview(result[preview_start:])
                    preview_start, last_preview = len(result), time.monotonic()
        finally:
            self._asr = None
        lease.ensure()
        atomic_json(partial, {"spans": result, "complete": True})
        if preview_start < len(result):
            lease.preview(result[preview_start:])
        lease.progress("语音识别完成", 100)
        return result

    def pdf(self, source: Path, directory: Path, lease) -> list[dict]:
        from pypdf import PdfReader

        reader = PdfReader(source)
        if reader.is_encrypted or len(reader.pages) > 200:
            raise ValueError("PDF requires an unlocked file with at most 200 pages")
        result = []
        rendered = None
        try:
            for number, page in enumerate(reader.pages):
                lease.ensure()
                text = (page.extract_text() or "").strip()
                origin = "PDF"
                if len(text) < 20:
                    import pypdfium2

                    if rendered is None:
                        rendered = pypdfium2.PdfDocument(source)
                    frame = directory / f"page-{number + 1}.png"
                    pdf_page = rendered[number]
                    width, height = pdf_page.get_size()
                    if width * height * 2.25 > 25_000_000:
                        pdf_page.close()
                        raise ValueError("PDF page exceeds rasterization limit")
                    bitmap = pdf_page.render(scale=1.5)
                    bitmap.to_pil().save(frame)
                    bitmap.close()
                    pdf_page.close()
                    text, origin = self.ocr(frame), "OCR"
                for offset in range(0, len(text), 2000):
                    result.append(
                        {
                            "id": f"p{number + 1:04}-{offset // 2000:03}",
                            "text": text[offset : offset + 2000],
                            "page": number + 1,
                            "start_ms": 0,
                            "end_ms": 0,
                            "source": origin,
                        }
                    )
                lease.progress(
                    f"解析课件第{number + 1}页", min(60, 10 + (number + 1) * 50 // len(reader.pages))
                )
        finally:
            if rendered:
                rendered.close()
        if not result:
            raise ValueError("No readable PDF content")
        return result

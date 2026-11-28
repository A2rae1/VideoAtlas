"""Same-input component comparison: original DoVideoAI Java code vs our Python frames.

ASR/OCR/storage/telemetry/framework dependencies are inert test doubles. Only
real extraction, image hashing, deduplication and timestamp code are measured.
No upstream application service, provider API or model is started.
"""

import base64
import hashlib
import json
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
from videoatlas import media
from videoatlas.config import load
from videoatlas.files import atomic_json
from videoatlas.media import MediaParser

EXPECTED = "421dcd2e70e5298ff4d719d2ac8cc4f7c063785b"
STUBS = {
    "org/springframework/stereotype/Service.java": "package org.springframework.stereotype; public @interface Service {}",
    "org/springframework/beans/factory/annotation/Qualifier.java": "package org.springframework.beans.factory.annotation; public @interface Qualifier {String value();}",
    "org/springframework/scheduling/concurrent/ThreadPoolTaskExecutor.java": "package org.springframework.scheduling.concurrent; public class ThreadPoolTaskExecutor {public <T> java.util.concurrent.Future<T> submit(java.util.concurrent.Callable<T> c){var f=new java.util.concurrent.FutureTask<T>(c);f.run();return f;}}",
    "org/slf4j/Logger.java": "package org.slf4j; public class Logger {public void warn(String s,Object... args){}}",
    "org/slf4j/LoggerFactory.java": "package org.slf4j; public class LoggerFactory {public static Logger getLogger(Class<?> c){return new Logger();}}",
    "com/example/server/service/SegmentedTranscriptionService.java": 'package com.example.server.service; public class SegmentedTranscriptionService {public java.util.List<com.example.server.dto.TranscriptSegment> transcribe(String s,java.nio.file.Path p,String t){throw new UnsupportedOperationException("ASR forbidden in frame-only test");}}',
    "com/example/server/service/AgentTelemetry.java": "package com.example.server.service; public class AgentTelemetry {public void increment(String t,String k,int n){}}",
    "com/example/server/utils/OcrUtils.java": 'package com.example.server.utils; public class OcrUtils {public String recognize(java.io.File f){return "";}}',
    "com/example/server/utils/MinioUtils.java": 'package com.example.server.utils; public class MinioUtils {public String readableSource(String s){return s;} public String uploadLocalFile(java.io.File f,String n,String p){return f.toString();} public boolean isManagedFile(String f,String p){return false;} public void removeFile(String s){throw new UnsupportedOperationException("No storage allowed");}}',
    "FrameHarness.java": """import java.nio.file.*;import java.util.*;
import com.example.server.service.*;import com.example.server.utils.*;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
public class FrameHarness {public static void main(String[] args)throws Exception{
var service=new VideoContextService(new SegmentedTranscriptionService(),new OcrUtils(),new MinioUtils(),new ThreadPoolTaskExecutor(),new ThreadPoolTaskExecutor(),new AgentTelemetry());
var method=VideoContextService.class.getDeclaredMethod("extractKeyFrames",String.class,Path.class,String.class,List.class);method.setAccessible(true);
long begin=System.nanoTime();var rows=(List<?>)method.invoke(service,args[0],Path.of(args[1]),"frame-component",new ArrayList<String>());
System.out.println("ELAPSED\\t"+(System.nanoTime()-begin)/1e9);
for(Object row:rows){var t=row.getClass().getDeclaredMethod("timestampMs");var p=row.getClass().getDeclaredMethod("frameName");t.setAccessible(true);p.setAccessible(true);System.out.println("FRAME\\t"+t.invoke(row)+"\\t"+Base64.getEncoder().encodeToString(p.invoke(row).toString().getBytes(java.nio.charset.StandardCharsets.UTF_8)));}
}}""",
}


def info(path, timestamp):
    with Image.open(path) as picture:
        size = list(picture.size)
    return {
        "path": str(path),
        "time_ms": timestamp,
        "bytes": path.stat().st_size,
        "size": size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def main():
    root = Path(__file__).resolve().parents[2]
    output = root / "VideoAtlas/.local/verification/external-frame-comparison" / uuid.uuid4().hex[:10]
    output.mkdir(parents=True, exist_ok=True)
    report_path = root / "项目八股/审查/2026-11-20/第八轮/同输入抽帧组件对照.json"
    if report_path.exists():
        raise ValueError("Preserve previous component run")
    reference = root / "DoVideoAI"
    commit = subprocess.check_output(["git", "-C", str(reference), "rev-parse", "HEAD"], text=True).strip()
    if commit != EXPECTED:
        raise ValueError("Reference version changed")
    java_root = reference / "server/src/main/java"
    originals = [
        java_root / path
        for path in [
            "com/example/server/service/VideoContextService.java",
            "com/example/server/dto/VideoContext.java",
            "com/example/server/dto/TranscriptSegment.java",
        ]
    ]
    before = {str(p.relative_to(reference)): hashlib.sha256(p.read_bytes()).hexdigest() for p in originals}
    report = {
        "reference_commit": commit,
        "reference_source_sha256": before,
        "scope": __doc__,
        "test_doubles": list(STUBS),
        "same_machine": True,
        "paid_calls": 0,
        "runs": [],
    }
    settings = load()
    corpus = json.loads((root / "项目八股/审查/2026-11-20/W3C课程清单.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="compile-", dir=output) as compile_dir:
        build = Path(compile_dir)
        for path, source in STUBS.items():
            target = build / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
        classes = build / "classes"
        classes.mkdir()
        result = subprocess.run(
            [
                "javac",
                "-encoding",
                "UTF-8",
                "-d",
                str(classes),
                *map(str, originals),
                *map(str, build.rglob("*.java")),
            ],
            capture_output=True,
            encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=40,
        )
        if result.returncode:
            raise RuntimeError(result.stderr[:3000])
        for source_key, filename in [
            ("captions", "video-captions.mp4"),
            ("keyboard", "keyboard-compatibility.mp4"),
        ]:
            video = root / "VideoAtlas/.local/verification/independent-w3c" / filename
            digest = hashlib.sha256(video.read_bytes()).hexdigest()
            if digest != corpus["source_hashes"][source_key]:
                raise ValueError("Benchmark source changed")
            upstream_dir = output / (source_key + "-upstream")
            upstream_dir.mkdir(exist_ok=True)
            measured = subprocess.run(
                [
                    "java",
                    "-Dfile.encoding=UTF-8",
                    "-cp",
                    str(classes),
                    "FrameHarness",
                    str(video),
                    str(upstream_dir),
                ],
                capture_output=True,
                encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=90,
                check=True,
            )
            upstream = []
            for line in measured.stdout.splitlines():
                if line.startswith("ELAPSED\t"):
                    elapsed = float(line.split("\t")[1])
                if line.startswith("FRAME\t"):
                    _, timestamp, path = line.split("\t", 2)
                    upstream.append(info(Path(base64.b64decode(path).decode("utf-8")), int(timestamp)))
            report["runs"].append(
                {
                    "source": source_key,
                    "source_sha256": digest,
                    "strategy": "original-upstream-component",
                    "elapsed_seconds": elapsed,
                    "frame_count": len(upstream),
                    "frames": upstream,
                }
            )
            own_dir = output / (source_key + "-ours")
            own_dir.mkdir(exist_ok=True)
            parser = MediaParser(settings)
            selected = []
            parser.ocr = lambda path, selected=selected: selected.append(Path(path)) or ""
            logs = []
            original_run = media.run_process

            def capture(*args, original_run=original_run, logs=logs, **kwargs):
                text = original_run(*args, **kwargs)
                logs.append(text)
                return text

            media.run_process = capture
            probe = subprocess.check_output(
                [
                    settings.ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=nw=1:nk=1",
                    str(video),
                ],
                text=True,
            )
            began = time.perf_counter()
            try:
                parser.frames(
                    video,
                    own_dir,
                    SimpleNamespace(ensure=lambda: None, progress=lambda *_: None, preview=lambda *_: None),
                    float(probe),
                )
            finally:
                media.run_process = original_run
            own_elapsed = time.perf_counter() - began
            import re

            timed = {}
            for channel in ["interval", "scene"]:
                times = [
                    float(x)
                    for x in re.findall(
                        r"showinfo@" + channel + r"[^\n]*pts_time:\s*([\d.]+)", "\n".join(logs)
                    )
                ]
                timed.update(
                    (str(p), int(t * 1000))
                    for p, t in zip(
                        sorted((own_dir / "frames").glob(channel + "-*.png")), times, strict=False
                    )
                )
            own = [info(p, timed[str(p)]) for p in selected]
            report["runs"].append(
                {
                    "source": source_key,
                    "source_sha256": digest,
                    "strategy": "original-our-frame-component",
                    "elapsed_seconds": own_elapsed,
                    "frame_count": len(own),
                    "frames": own,
                }
            )
            atomic_json(report_path, report)
    assert before == {
        str(p.relative_to(reference)): hashlib.sha256(p.read_bytes()).hexdigest() for p in originals
    }
    report["reference_unchanged"] = True
    report["ffmpeg"] = subprocess.check_output([settings.ffmpeg, "-version"], text=True).splitlines()[0]
    atomic_json(report_path, report)
    for row in report["runs"]:
        print(row["source"], row["strategy"], row["frame_count"], round(row["elapsed_seconds"], 3))


if __name__ == "__main__":
    main()

"""Bounded FFmpeg frame handoff; only atomically published images reach OCR."""

import math
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path


class FrameExtractionError(RuntimeError):
    pass


@dataclass(frozen=True)
class Frame:
    path: Path
    seconds: float
    branch: str
    number: int


def frames(args, directory, ensure, duration, stats=None, capacity=4, timeout=2400):
    if not 1 <= capacity <= 8:
        raise ValueError("Bounded frame queue required")
    ensure()
    started = time.monotonic()
    state = stats if stats is not None else {}
    handoff, done, stop = queue.Queue(capacity), threading.Event(), threading.Event()
    errors = []
    timestamps, logs_done = queue.Queue(160), threading.Event()
    process = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    state["decoder_pid"] = process.pid

    def check():
        ensure()
        if stop.is_set():
            raise RuntimeError("FRAME_PIPELINE_CANCELLED")
        if time.monotonic() - started > timeout:
            raise TimeoutError("Frame pipeline deadline exceeded")

    def read_log():
        log_bytes = 0
        try:
            while line := process.stderr.readline(8192):
                check()
                log_bytes += len(line)
                if log_bytes > 2_000_000:
                    raise FrameExtractionError("FRAME_LOG_LIMIT")
                text = line.decode("utf-8", errors="replace")
                match = re.search(
                    r"showinfo@(interval|scene)\b.*?\bn:\s*(\d+).*?\bpts_time:\s*([-\deE+.]+)", text
                )
                if not match:
                    continue
                branch, number, seconds = match[1], int(match[2]), float(match[3])
                if number >= 80 or not math.isfinite(seconds) or not 0 <= seconds <= duration + 0.25:
                    continue
                # Never block draining stderr on file publication: FFmpeg may
                # log several frames before its encoder publishes the first.
                timestamps.put_nowait((branch, number, seconds))
        except Exception as error:  # noqa: BLE001 - forwarded to the lease owner
            errors.append(error)
        finally:
            state["decoder_log_closed_seconds"] = time.monotonic() - started
            logs_done.set()

    def produce():
        count = 0
        pending = []
        try:
            while not logs_done.is_set() or not timestamps.empty() or pending:
                check()
                if errors:
                    raise errors[0]
                while not timestamps.empty():
                    try:
                        branch, number, seconds = timestamps.get_nowait()
                        pending.append(
                            Frame(directory / f"{branch}-{number + 1:04d}.png", seconds, branch, number)
                        )
                    except queue.Empty:
                        pass
                emitted = False
                for frame in list(pending):
                    if not frame.path.is_file():
                        continue
                    # A sparse scene branch may flush its first PNG only at
                    # EOF. Do not hold all interval frames behind that branch.
                    while True:
                        check()
                        try:
                            handoff.put(frame, timeout=0.1)
                            break
                        except queue.Full:
                            pass
                    pending.remove(frame)
                    count += 1
                    emitted = True
                    state["emitted"] = count
                    state["queue_peak"] = max(state.get("queue_peak", 0), handoff.qsize())
                if not emitted:
                    if (
                        process.poll() is not None
                        and logs_done.is_set()
                        and pending
                        and not any(f.path.is_file() for f in pending)
                    ):
                        raise FrameExtractionError("FRAME_PUBLICATION_MISSING")
                    time.sleep(0.02)
            while process.poll() is None:
                check()
                time.sleep(0.02)
            if process.returncode:
                raise FrameExtractionError("FRAME_DECODER_FAILED")
            if not count and list(directory.glob("*.png")):
                raise FrameExtractionError("FRAME_TIMESTAMP_MISSING")
            state["handoff_completed_seconds"] = time.monotonic() - started
        except Exception as error:  # noqa: BLE001 - deliver the producer failure to the lease-owning consumer
            errors.append(error)
        finally:
            done.set()

    reader = threading.Thread(target=read_log, name="frame-log", daemon=True)
    producer = threading.Thread(target=produce, name="frame-decoder", daemon=True)
    reader.start()
    producer.start()
    try:
        while not done.is_set() or not handoff.empty():
            check()
            if errors:
                raise errors[0]
            try:
                item = handoff.get(timeout=0.1)
            except queue.Empty:
                continue
            state.setdefault("first_handoff_seconds", time.monotonic() - started)
            yield item
        if errors:
            raise errors[0]
    finally:
        stop.set()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        producer.join(timeout=5)
        reader.join(timeout=5)
        process.stderr.close()
        state["decoder_stopped"] = process.poll() is not None
        state["reader_stopped"] = not producer.is_alive() and not reader.is_alive()
        if producer.is_alive() or reader.is_alive():
            raise RuntimeError("Frame reader did not stop")

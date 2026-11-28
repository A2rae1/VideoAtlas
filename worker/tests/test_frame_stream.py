import base64
import json
import sys
import threading

import psutil
import pytest
from PIL import Image

from videoatlas.frame_stream import FrameExtractionError, frames

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aB9sAAAAASUVORK5CYII="
)


def decoder(tmp_path, lines):
    script = tmp_path / "decoder.py"
    script.write_text(
        "import sys,time,base64,os\nfrom pathlib import Path\n"
        + f"root=Path({str(tmp_path)!r}); png={PNG!r}\n"
        + lines,
        "utf-8",
    )
    return [sys._base_executable, str(script)]


def test_atomic_publication_does_not_read_an_incomplete_frame(tmp_path):
    args = decoder(
        tmp_path,
        """p=root/'interval-0001.png.tmp'
p.write_bytes(png[:20])
print('[showinfo@interval] n: 0 pts_time:0',file=sys.stderr,flush=True)
time.sleep(.15)
p.write_bytes(png);os.replace(p,root/'interval-0001.png')
""",
    )
    state = {}
    result = list(frames(args, tmp_path, lambda: None, 1, stats=state))
    assert len(result) == 1 and result[0].seconds == 0
    with Image.open(result[0].path) as image:
        image.load()
    assert state["decoder_stopped"] and state["reader_stopped"]


def test_decoder_failure_after_a_frame_never_becomes_success(tmp_path):
    args = decoder(
        tmp_path,
        """(root/'interval-0001.png').write_bytes(png)
print('[showinfo@interval] n: 0 pts_time:0',file=sys.stderr,flush=True)
sys.exit(7)
""",
    )
    with pytest.raises(FrameExtractionError, match="DECODER_FAILED"):
        list(frames(args, tmp_path, lambda: None, 1))


def test_missing_timestamp_cannot_silently_publish_a_visual_only_result(tmp_path):
    args = decoder(tmp_path, "(root/'interval-0001.png').write_bytes(png)\n")
    with pytest.raises(FrameExtractionError, match="TIMESTAMP_MISSING"):
        list(frames(args, tmp_path, lambda: None, 1))


def test_sparse_scene_flush_cannot_block_already_published_interval_frames(tmp_path):
    args = decoder(
        tmp_path,
        """(root/'interval-0001.png').write_bytes(png)
print('[showinfo@interval] n: 0 pts_time:0',file=sys.stderr,flush=True)
print('[showinfo@scene] n: 0 pts_time:0',file=sys.stderr,flush=True)
(root/'interval-0002.png').write_bytes(png)
print('[showinfo@interval] n: 1 pts_time:30',file=sys.stderr,flush=True)
deadline=time.monotonic()+2
while not (root/'consumed').exists() and time.monotonic()<deadline:time.sleep(.01)
if not (root/'consumed').exists():sys.exit(8)
(root/'scene-0001.png').write_bytes(png)
""",
    )
    observed = []
    for item in frames(args, tmp_path, lambda: None, 60):
        observed.append((item.branch, item.seconds))
        if item.branch == "interval" and item.number == 1:
            (tmp_path / "consumed").touch()
    assert observed == [("interval", 0), ("interval", 30), ("scene", 0)]


def test_timestamp_without_output_is_not_a_valid_empty_video(tmp_path):
    args = decoder(tmp_path, "print('[showinfo@interval] n: 0 pts_time:0',file=sys.stderr,flush=True)\n")
    with pytest.raises(FrameExtractionError, match="PUBLICATION_MISSING"):
        list(frames(args, tmp_path, lambda: None, 1))


def test_cancellation_closes_a_full_handoff_and_owned_decoder(tmp_path):
    args = decoder(
        tmp_path,
        """for n in range(8):
 (root/f'interval-{n+1:04}.png').write_bytes(png)
 print(f'[showinfo@interval] n: {n} pts_time:{n}',file=sys.stderr,flush=True)
time.sleep(30)
""",
    )
    state, cancelled = {}, threading.Event()

    def ensure():
        if cancelled.is_set():
            raise RuntimeError("lease cancelled")

    iterator = frames(args, tmp_path, ensure, 8, stats=state, capacity=2)
    next(iterator)
    cancelled.wait(0.15)
    cancelled.set()
    with pytest.raises(RuntimeError, match="lease cancelled"):
        next(iterator)
    iterator.close()
    assert state["queue_peak"] <= 2
    assert not psutil.pid_exists(state["decoder_pid"])
    assert state["reader_stopped"]


def test_repeated_pixels_at_different_times_keep_time_references_and_one_ocr(tmp_path, monkeypatch):
    from videoatlas import media
    from videoatlas.config import Settings
    from videoatlas.frame_stream import Frame

    inputs = []
    for name in ("interval-1.png", "scene-1.png", "interval-2.png"):
        path = tmp_path / name
        path.write_bytes(PNG)
        inputs.append(path)

    def emit(*args, **kwargs):
        yield Frame(inputs[0], 0, "interval", 0)
        yield Frame(inputs[1], 0, "scene", 0)
        yield Frame(inputs[2], 30, "interval", 1)

    monkeypatch.setattr(media, "stream_frames", emit)
    parser = media.MediaParser(Settings(_env_file=None, data=tmp_path, ocr_streaming=True))
    calls, previews = [], []
    parser.ocr = lambda path: calls.append(path) or "same text"
    from types import SimpleNamespace

    spans = parser.frames(
        tmp_path / "source",
        tmp_path,
        SimpleNamespace(ensure=lambda: None, progress=lambda *a: None, preview=previews.extend),
        60,
    )
    assert len(calls) == 1 and len(spans) == 2
    assert [x["start_ms"] for x in spans] == [0, 30000]
    assert len({x["id"] for x in spans}) == 2 and spans == previews
    assert json.loads((tmp_path / "ocr-progress.json").read_text("utf-8"))

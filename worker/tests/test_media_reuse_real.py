import hashlib
import io
import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from PIL import Image

from videoatlas import visual
from videoatlas.storage import Storage


@pytest.mark.skipif(not all(map(shutil.which, ["ffmpeg", "ffprobe"])), reason="requires FFmpeg")
def test_real_media_reuse(tmp_path, monkeypatch):
    source = tmp_path / "a/v/movie.mp4"
    source.parent.mkdir(parents=True)
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=320x180:r=10:d=6",
            "-vf",
            "drawbox=w=iw:h=ih:c=white:t=fill:enable='between(t,1,1.9)',"
            "drawbox=x=140:y=70:w=40:h=40:c=white:t=fill:enable='between(t,4,4.9)'",
            "-c:v",
            "mpeg4",
            str(source),
        ],
        check=True,
    )
    log = subprocess.run(
        ["ffmpeg", "-i", str(source), "-vf", "select='eq(n,0)+gt(scene,0.3)',showinfo", "-f", "null", "-"],
        capture_output=True,
        check=True,
    ).stderr
    scenes = [float(t) for t in re.findall(rb"pts_time:\s*([\d.]+)", log)]
    print("scene times", scenes, "source bytes", source.stat().st_size)
    settings = SimpleNamespace(
        storage="local",
        data=tmp_path,
        local_object_root=tmp_path,
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
        max_duration_seconds=60,
    )
    storage = Storage.__new__(Storage)
    storage.settings = settings
    asset = dict(
        id="v",
        kind="VIDEO",
        revision=1,
        object_key="a/v/movie.mp4",
        byte_size=source.stat().st_size,
        content_hash=hashlib.sha256(source.read_bytes()).hexdigest(),
    )
    calls = []
    run = visual.run_process

    def record(args, *a, **kw):
        calls.append(args[0])
        return run(args, *a, **kw)

    def post(path, body):
        raw = visual.base64.b64decode(body["jpeg_base64"])
        with Image.open(io.BytesIO(raw)) as img:
            assert img.convert("L").getpixel((img.width // 2, img.height // 2)) > 200
        return dict(
            asset_id="v",
            revision=1,
            video_sha=asset["content_hash"],
            start_ms=body["time_ms"],
            frame_sha=body["frame_sha"],
            job=path,
        )

    monkeypatch.setattr(visual, "run_process", record)
    lease = SimpleNamespace(
        control=SimpleNamespace(post=post), ensure=lambda: None, credentials=dict, job={"id": "1"}
    )
    reader = visual.VisualReader(settings, storage, lease, dict(owner="a", sources=[asset]))
    first = reader.read("v", [1500]) + reader.read("v", [4500])
    lease.job["id"] = "2"
    again = reader.read("v", [1500, 4500])
    assert [x["frame_sha"] for x in first] == [x["frame_sha"] for x in again]
    assert first[0]["job"] != again[0]["job"]
    print("calls", calls)
    assert calls == ["ffprobe", "ffmpeg", "ffmpeg"]
    assert not list(tmp_path.rglob("source.bin"))
    source.write_bytes(bytes(asset["byte_size"]))
    with pytest.raises(ValueError, match="checksum"):
        reader.read("v", [2500])

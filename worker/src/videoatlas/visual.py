"""Read bounded original pixels; generated descriptions are never source quotations."""

import base64
import hashlib
import io
import json
import os

from filelock import FileLock, Timeout
from PIL import Image

from .files import atomic_json
from .media import media_input, run_process

POLICY = "raw-frame-jpeg-q3-max1280-v1"


class VisualReader:
    def __init__(self, settings, storage, lease, payload):
        self.settings, self.storage, self.lease, self.payload = settings, storage, lease, payload

    @staticmethod
    def cached_frame(directory, at, source):
        frame, record = directory / f"{at}.jpg", directory / f"{at}.json"
        try:
            metadata = json.loads(record.read_text(encoding="utf-8"))
            raw = frame.read_bytes()
            return (
                metadata.get("asset_id") == source["id"]
                and metadata.get("revision") == source["revision"]
                and metadata.get("video_sha") == source["content_hash"]
                and metadata.get("start_ms") == at
                and metadata.get("decoder_policy") == POLICY
                and len(raw) <= 512 * 1024
                and hashlib.sha256(raw).hexdigest() == metadata.get("frame_sha")
            )
        except (OSError, ValueError, TypeError, AttributeError):
            return False

    def read(self, asset_id, times):
        sources = [s for s in self.payload["sources"] if s["id"] == asset_id and s["kind"] == "VIDEO"]
        if len(sources) != 1:
            raise ValueError("Video is not in this task's authorized source scope")
        if (
            not isinstance(times, list)
            or not 1 <= len(times) <= 4
            or any(type(t) is not int or not 0 <= t < 7_200_000 for t in times)
            or len(set(times)) != len(times)
        ):
            raise ValueError("Read one to four distinct integer timestamps in milliseconds")
        source = sources[0]
        identity = json.dumps(
            [self.payload["owner"], asset_id, source["revision"], source["content_hash"], POLICY]
        )
        directory = self.settings.data / "visual" / hashlib.sha256(identity.encode()).hexdigest()
        directory.mkdir(parents=True, exist_ok=True)
        lock = FileLock(directory / "writer.lock")
        while True:
            self.lease.ensure()
            try:
                lock.acquire(timeout=0.2)
                break
            except Timeout:
                self.lease.ensure()
        try:
            original = directory / "source.bin"
            missing = [at for at in times if not self.cached_frame(directory, at, source)]
            manifest = directory / "input.json"
            try:
                info = json.loads(manifest.read_text(encoding="utf-8"))
                duration = float(info["duration"])
                valid = info.get("video_sha") == source["content_hash"] and info.get("policy") == POLICY
                valid = valid and 0 < duration <= self.settings.max_duration_seconds
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                valid = False
            if valid and any(t >= duration * 1000 for t in times):
                raise ValueError("Requested frame is outside the actual video duration")
            if missing or not valid:
                self.storage.download(self.payload["owner"], source, original, self.lease.ensure)
            if not valid:
                info = json.loads(
                    run_process(
                        [
                            self.settings.ffprobe,
                            "-v",
                            "error",
                            *media_input(original),
                            "-show_entries",
                            "format=duration",
                            "-of",
                            "json",
                        ],
                        self.lease.ensure,
                        timeout=30,
                    )
                )
                duration = float(info["format"]["duration"])
                self.lease.ensure()
                atomic_json(
                    manifest, {"duration": duration, "video_sha": source["content_hash"], "policy": POLICY}
                )
            if not 0 < duration <= self.settings.max_duration_seconds or any(
                t >= duration * 1000 for t in times
            ):
                raise ValueError("Requested frame is outside the actual video duration")
            receipts = []
            for at in times:
                self.lease.ensure()
                frame = directory / f"{at}.jpg"
                if at in missing:
                    temporary = directory / f"{at}.part.jpg"
                    try:
                        run_process(
                            [
                                self.settings.ffmpeg,
                                "-hide_banner",
                                "-loglevel",
                                "error",
                                "-y",
                                "-threads",
                                "2",
                                "-ss",
                                str(at / 1000),
                                *media_input(original),
                                "-frames:v",
                                "1",
                                "-vf",
                                "scale=1280:1280:force_original_aspect_ratio=decrease",
                                "-q:v",
                                "3",
                                str(temporary),
                            ],
                            self.lease.ensure,
                            timeout=30,
                        )
                        raw = temporary.read_bytes()
                        if len(raw) > 512 * 1024:
                            with Image.open(io.BytesIO(raw)) as image:
                                image.convert("RGB").save(temporary, format="JPEG", quality=70)
                        if temporary.stat().st_size > 512 * 1024:
                            raise ValueError("Frame exceeds pixel byte budget")
                        self.lease.ensure()
                        os.replace(temporary, frame)
                    finally:
                        temporary.unlink(missing_ok=True)
                raw = frame.read_bytes()
                receipt = self.lease.control.post(
                    f"jobs/{self.lease.job['id']}/frames",
                    self.lease.credentials()
                    | {
                        "asset_id": asset_id,
                        "revision": source["revision"],
                        "video_sha": source["content_hash"],
                        "frame_sha": hashlib.sha256(raw).hexdigest(),
                        "time_ms": at,
                        "jpeg_base64": base64.b64encode(raw).decode("ascii"),
                    },
                )
                receipt["decoder_policy"] = POLICY
                atomic_json(directory / f"{at}.json", receipt)
                receipts.append(receipt)
            return receipts
        finally:
            # Avoid retaining another full copy of a potentially multi-GB upload.
            (directory / "source.bin").unlink(missing_ok=True)
            lock.release()

    def image_part(self, receipt):
        source = next((s for s in self.payload["sources"] if s["id"] == receipt["asset_id"]), None)
        if (
            source is None
            or source["revision"] != receipt["revision"]
            or source["content_hash"] != receipt["video_sha"]
        ):
            raise ValueError("Visual evidence no longer belongs to the source manifest")
        identity = json.dumps(
            [
                self.payload["owner"],
                source["id"],
                source["revision"],
                source["content_hash"],
                POLICY,
            ]
        )
        path = (
            self.settings.data
            / "visual"
            / hashlib.sha256(identity.encode()).hexdigest()
            / f"{receipt['start_ms']}.jpg"
        )
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != receipt["frame_sha"]:
            raise ValueError("Cached visual pixels changed; refuse to cite a different frame")
        return {
            "type": "image_url",
            "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii"),
                "detail": "original",
            },
        }

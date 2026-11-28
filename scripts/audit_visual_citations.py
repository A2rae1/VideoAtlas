"""Independently compare authenticated frame bytes with a new decode of the source video."""

import hashlib
import json
import sqlite3
import subprocess
import tempfile
from pathlib import Path

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json
from videoatlas.media import media_input

root = Path(__file__).resolve().parents[2]
directory = root / "项目八股/审查/2026-11-20/第九轮"
target = directory / "交付引文与原图独立核对.json"
if target.exists():
    raise ValueError("Preserve the existing independent audit")
corpus = json.loads((directory.parent / "W3C课程清单.json").read_text(encoding="utf-8"))
first = json.loads((directory / "正式视觉_首批两题.json").read_text(encoding="utf-8"))
final = json.loads((directory / "正式视觉_交付12题.json").read_text(encoding="utf-8"))
recovery = json.loads((directory / "上下文失败恢复实测.json").read_text(encoding="utf-8"))
records = first["results"] + [
    r
    if r["id"] != "C10"
    else r
    | {
        "state": recovery["state"],
        "citations": recovery["result"]["citations"],
        "recovered": True,
    }
    for r in final["results"]
]
credentials = json.loads(
    (root / "VideoAtlas/.local/verification/optimization-r1-account.json").read_text(encoding="utf-8")
)
settings = load()
videos = {
    "captions": root / "VideoAtlas/.local/verification/independent-w3c/video-captions.mp4",
    "keyboard": root / "VideoAtlas/.local/verification/independent-w3c/keyboard-compatibility.mp4",
}
for name, path in videos.items():
    with path.open("rb") as file:
        assert hashlib.file_digest(file, "sha256").hexdigest() == corpus["source_hashes"][name]
checked, frames, texts, cache = [], 0, 0, {}
database = (settings.data / "evidence.sqlite3").as_uri() + "?mode=ro"
with (
    httpx.Client(base_url=settings.control_url + "/api/", timeout=30) as client,
    sqlite3.connect(database, uri=True) as db,
    tempfile.TemporaryDirectory(prefix="visual-source-audit-") as tmp,
):
    identity = client.post("auth/login", json=credentials).raise_for_status().json()
    owner = identity["user"]["id"]
    client.headers["Authorization"] = "Bearer " + identity["token"]
    assets = {
        a["id"]: a for a in client.get("courses/" + corpus["course"] + "/assets").raise_for_status().json()
    }
    for record in records:
        for cite in record["citations"]:
            assert cite["asset_id"] == corpus["assets"][record["source"]]
            if cite["source"] != "VISUAL":
                stored = db.execute(
                    "SELECT owner,course,body FROM span WHERE key=?", (cite["key"],)
                ).fetchone()
                assert stored and stored[0] == owner and stored[1] == corpus["course"]
                source = json.loads(stored[2])
                assert cite["span_id"] == source["id"] and cite["quote"] in source["text"]
                for field in ["asset_id", "revision", "start_ms", "end_ms", "source"]:
                    assert cite[field] == source.get(field)
                texts += 1
                continue
            asset = assets[cite["asset_id"]]
            assert asset["owner_id"] == owner and asset["revision"] == cite["revision"]
            assert asset["content_hash"] == cite["video_sha"] == corpus["source_hashes"][record["source"]]
            response = client.get("frames/" + cite["frame_id"]).raise_for_status()
            assert response.headers["content-type"].startswith("image/jpeg")
            assert hashlib.sha256(response.content).hexdigest() == cite["frame_sha"]
            with httpx.Client() as anonymous:
                assert (
                    anonymous.get(settings.control_url + "/api/frames/" + cite["frame_id"]).status_code == 401
                )
            key = (cite["video_sha"], cite["start_ms"])
            if key not in cache:
                image = Path(tmp) / f"{len(cache)}.jpg"
                subprocess.run(
                    [
                        settings.ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-threads",
                        "2",
                        "-ss",
                        str(cite["start_ms"] / 1000),
                        *media_input(videos[record["source"]]),
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale=1280:1280:force_original_aspect_ratio=decrease",
                        "-q:v",
                        "3",
                        str(image),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
                cache[key] = hashlib.sha256(image.read_bytes()).hexdigest()
            assert cache[key] == cite["frame_sha"], "Authorized displayed frame differs from source decode"
            frames += 1
            checked.append(
                {
                    "case": record["id"],
                    "job_id": record["job_id"],
                    "frame_id": cite["frame_id"],
                    "asset_id": cite["asset_id"],
                    "revision": cite["revision"],
                    "time_ms": cite["start_ms"],
                    "frame_sha": cite["frame_sha"],
                    "http_pixels_match": True,
                    "source_decode_match": True,
                    "unauthenticated_status": 401,
                }
            )
atomic_json(
    target,
    {
        "scope": "Identity/pixel/quote integrity only, not semantic correctness; two preliminary plus twelve delivery logical tasks, including recovered C10",
        "cases": len(records),
        "visual_citation_records": frames,
        "unique_decoded_frames": len(cache),
        "text_citation_records": texts,
        "checks": checked,
        "paid_calls": 0,
    },
)
print("Audited", frames, "visual citations and", texts, "text quotes; no model calls")

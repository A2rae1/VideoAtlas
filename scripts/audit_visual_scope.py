"""Verify all observed and cited frames from saved single-moment ASK runs, without model calls."""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json
from videoatlas.media import media_input

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("dataset", type=Path)
parser.add_argument("manifest", type=Path)
parser.add_argument("report", type=Path)
parser.add_argument("output", type=Path)
args = parser.parse_args()
if args.output.exists():
    raise ValueError("Preserve existing audit")
root = Path(__file__).resolve().parents[1]
private = root / ".local/verification"
settings = load()
dataset, manifest, report = [
    json.loads(p.read_text(encoding="utf-8-sig")) for p in [args.dataset, args.manifest, args.report]
]
assert dataset["source_hashes"] == manifest["source_hashes"] == report["source_hashes"]
questions = {r["id"]: r["question"] for r in dataset["cases"]}
files = dataset.get(
    "source_files",
    {
        "captions": "independent-w3c/video-captions.mp4",
        "keyboard": "independent-w3c/keyboard-compatibility.mp4",
    },
)
paths = {name: (private / path).resolve() for name, path in files.items()}
for name, path in paths.items():
    assert path.is_relative_to(private.resolve())
    with path.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == dataset["source_hashes"][name]
credentials = json.loads((private / "optimization-r1-account.json").read_text(encoding="utf-8"))
checks, cited = [], 0
with (
    httpx.Client(base_url=settings.control_url + "/api/", timeout=30) as client,
    tempfile.TemporaryDirectory(prefix="frame-scope-audit-") as tmp,
):
    identity = client.post("auth/login", json=credentials).raise_for_status().json()
    owner = identity["user"]["id"]
    client.headers["Authorization"] = "Bearer " + identity["token"]
    assets = {
        r["id"]: r for r in client.get("courses/" + manifest["course"] + "/assets").raise_for_status().json()
    }
    for case in report["results"]:
        assert case["state"] == "SUCCEEDED"
        tokens = re.findall(r"(\d+):([0-5]\d)", questions[case["id"]])
        assert len(tokens) == 1
        moment = (int(tokens[0][0]) * 60 + int(tokens[0][1])) * 1000
        frames = {}
        for event in case["tool_events"]:
            body = event["body"]
            assert body.get("name") != "coverage_retry", "Global recovery ran outside the requested moment"
            if body.get("name") == "read_video_frames" and body.get("valid"):
                frames.update({f["frame_id"]: f for f in body["evidence"]})
        assert frames, "No original frame was read"
        for cite in case["citations"]:
            assert cite["source"] == "VISUAL" and cite["frame_id"] in frames
            cited += 1
        for frame_id, frame in frames.items():
            assert frame["asset_id"] == manifest["assets"][case["source"]]
            source = assets[frame["asset_id"]]
            assert source["owner_id"] == owner
            assert frame["revision"] == source["revision"]
            assert frame["video_sha"] == dataset["source_hashes"][case["source"]] == source["content_hash"]
            assert frame["start_ms"] == frame["end_ms"] == moment
            raw = client.get("frames/" + frame_id).raise_for_status().content
            assert hashlib.sha256(raw).hexdigest() == frame["frame_sha"]
            image = Path(tmp) / f"{len(checks)}.jpg"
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
                    str(moment / 1000),
                    *media_input(paths[case["source"]]),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=1280:1280:force_original_aspect_ratio=decrease",
                    "-q:v",
                    "3",
                    str(image),
                ],
                capture_output=True,
                check=True,
                timeout=30,
            )
            assert hashlib.sha256(image.read_bytes()).hexdigest() == frame["frame_sha"]
            checks.append(
                {
                    "id": case["id"],
                    "frame_id": frame_id,
                    "time_ms": moment,
                    "frame_sha": frame["frame_sha"],
                    "source_decode_and_http_match": True,
                }
            )
atomic_json(
    args.output,
    {
        "scope": "Single-time pixel identity and no global recovery, not semantic correctness",
        "tasks": len(report["results"]),
        "observed_frames_checked": len(checks),
        "citation_records": cited,
        "checks": checks,
        "paid_calls": 0,
    },
)
print("Single-frame source audit passed:", len(checks), "observed frames;", cited, "citations")

"""Real S3 download/FFmpeg cold-warm component comparison; receipt registration is a test double."""

import base64
import hashlib
import json
import subprocess
import time
import types
from pathlib import Path
from types import SimpleNamespace

import httpx
from videoatlas import visual
from videoatlas.config import Settings, load
from videoatlas.files import atomic_json
from videoatlas.storage import Storage

root = Path(__file__).resolve().parents[1]
workspace = root.parent
directory = workspace / "项目八股/审查/2026-11-20/第十轮"
target = directory / "帧缓存同输入组件对照_高精度.json"
if target.exists():
    raise ValueError("Preserve existing comparison")
settings = load()
corpus = json.loads((directory.parent / "W3C课程清单.json").read_text(encoding="utf-8"))
credentials = json.loads(
    (root / ".local/verification/optimization-r1-account.json").read_text(encoding="utf-8")
)
with httpx.Client(base_url=settings.control_url + "/api/", timeout=20) as client:
    identity = client.post("auth/login", json=credentials).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + identity["token"]
    assets = client.get("courses/" + corpus["course"] + "/assets").raise_for_status().json()
    source = next(a for a in assets if a["id"] == corpus["assets"]["captions"])
payload = {"owner": identity["user"]["id"], "sources": [source]}
baseline = subprocess.run(
    ["git", "-C", str(root), "show", "160b79a:worker/src/videoatlas/visual.py"],
    capture_output=True,
    check=True,
).stdout
old = types.ModuleType("videoatlas.cache_baseline")
old.__package__ = "videoatlas"
exec(compile(baseline, "git:160b79a:visual.py", "exec"), old.__dict__)
report = {
    "scope": __doc__,
    "baseline_commit": "160b79a",
    "baseline_blob_sha256": hashlib.sha256(baseline).hexdigest(),
    "source_sha256": source["content_hash"],
    "source_bytes": source["byte_size"],
    "storage": settings.storage,
    "conditions": "Same host/input/time=20000ms, one cold and one warm invocation per strategy; no model calls; no end-to-end latency or statistical speed claim",
    "runs": [],
}
for name, module in [("r9_baseline", old), ("r10_candidate", visual)]:
    data = root / ".local/verification/r10-frame-cache-perf" / name
    if data.exists():
        raise ValueError("Use a new empty experiment directory")
    local = Settings(_env_file=None, **(settings.model_dump() | {"data": data}))
    data.mkdir(parents=True)
    storage = Storage(local)
    counters = {"gets": 0, "bytes": 0, "probe": 0, "decode": 0, "receipts": 0}
    get = storage.s3.get_object

    def counted_get(get=get, counters=counters, **kwargs):
        result = get(**kwargs)
        counters["gets"] += 1
        counters["bytes"] += result["ContentLength"]
        return result

    storage.s3.get_object = counted_get

    def post(path, body, counters=counters):
        counters["receipts"] += 1
        raw = base64.b64decode(body["jpeg_base64"])
        assert hashlib.sha256(raw).hexdigest() == body["frame_sha"]
        return {
            "frame_id": "component-only",
            "asset_id": body["asset_id"],
            "revision": body["revision"],
            "video_sha": body["video_sha"],
            "frame_sha": body["frame_sha"],
            "start_ms": body["time_ms"],
        }

    lease = SimpleNamespace(
        ensure=lambda: None,
        credentials=lambda: {},
        job={"id": "component-only"},
        control=SimpleNamespace(post=post),
    )
    original_run = module.run_process

    def run(args, *a, original_run=original_run, counters=counters, ffprobe=local.ffprobe, **kwargs):
        counters["probe" if args[0] == ffprobe else "decode"] += 1
        return original_run(args, *a, **kwargs)

    module.run_process = run
    try:
        reader = module.VisualReader(local, storage, lease, payload)
        for phase in ["cold", "warm"]:
            before = dict(counters)
            start = time.perf_counter()
            frame = reader.read(source["id"], [20000])[0]
            report["runs"].append(
                {
                    "strategy": name,
                    "phase": phase,
                    "seconds": round(time.perf_counter() - start, 6),
                    "counters": {k: v - before[k] for k, v in counters.items()},
                    "frame_sha": frame["frame_sha"],
                }
            )
    finally:
        module.run_process = original_run
assert len({r["frame_sha"] for r in report["runs"]}) == 1
atomic_json(target, report)
print("Same-pixel real S3/FFmpeg cache comparison complete; no model calls")

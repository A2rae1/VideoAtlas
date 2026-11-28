"""Retry the preserved context-budget failure, retaining logical job/receipts/checkpoints."""

import hashlib
import json
import time
from pathlib import Path

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json

root = Path(__file__).resolve().parents[2]
directory = root / "项目八股/审查/2026-11-20/第九轮"
target = directory / "上下文失败恢复实测.json"
if target.exists():
    raise ValueError("Preserve the existing recovery evidence")
previous = json.loads((directory / "正式视觉_交付12题.json").read_text(encoding="utf-8"))
failed = next(r for r in previous["results"] if r["id"] == "C10")
credentials = json.loads(
    (root / "VideoAtlas/.local/verification/optimization-r1-account.json").read_text(encoding="utf-8")
)
source = root / "VideoAtlas/worker/src/videoatlas"
code_hash = hashlib.sha256(
    b"".join(p.read_bytes() for p in sorted(source.glob("*.py")) + sorted((source / "skills").glob("*.json")))
).hexdigest()
with httpx.Client(base_url=load().control_url + "/api/", timeout=40) as client:

    def call(method, path, **kwargs):
        return client.request(method, path, **kwargs).raise_for_status().json()

    client.headers["Authorization"] = "Bearer " + call("POST", "auth/login", json=credentials)["token"]
    path = "jobs/" + failed["job_id"]
    job = call("GET", path)
    assert job["state"] == "FAILED" and job["error_code"] == "CONTEXT_BUDGET_EXCEEDED"
    report = {
        "scope": __doc__,
        "id": "C10",
        "job_id": job["id"],
        "source_hashes": previous["source_hashes"],
        "worker_sha256": code_hash,
        "before_generation": job["generation"],
        "before_error": job["error_code"],
        "budget_before": call("GET", "budget"),
        "calls_before": len(call("GET", path + "/usage")),
    }
    atomic_json(target, report)
    start = time.monotonic()
    job = call("POST", path + "/retry")
    while job["state"] not in {"FAILED", "SUCCEEDED", "CANCELLED"}:
        if time.monotonic() - start > 180:
            client.post(path + "/cancel").raise_for_status()
            raise TimeoutError("bounded recovery timed out")
        time.sleep(1)
        job = call("GET", path)
    result = json.loads(job["result"]) if job["result"] else {}
    report.update(
        state=job["state"],
        error=job["error_code"],
        generation=job["generation"],
        elapsed_seconds=round(time.monotonic() - start, 3),
        result=result,
        calls_after=len(call("GET", path + "/usage")),
        budget_after=call("GET", "budget"),
    )
    atomic_json(target, report)
    print("C10 recovery", job["state"], "additional calls", report["calls_after"] - report["calls_before"])

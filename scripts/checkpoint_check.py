"""Real process crash after persisted LangGraph result, before Java completion."""

import json
import os
import subprocess
import sys
import time
import uuid

from faults import worker as worker_action
from integration import PRIVATE, ROOT, Harness
from videoatlas.config import load
from videoatlas.control import Lease
from videoatlas.telemetry import job_parent, span
from videoatlas.worker import Worker


def crash(job_id):
    settings = load()
    executor = Worker(settings)
    job = executor.control.post("claim", {"worker": "checkpoint-crash", "kinds": ["ASK"]})
    assert job["id"] == job_id
    with (
        Lease(executor.control, job, "checkpoint-crash") as lease,
        span("worker.checkpoint-crash", parent=job_parent(job)),
    ):
        executor.reason(json.loads(job["payload"]), job, lease)
        (PRIVATE / "checkpoint-precrash.json").write_text(
            json.dumps({"job": job_id, "generation": job["generation"], "graph_result_saved": True}),
            encoding="utf-8",
        )
        os._exit(23)


def main():
    h = Harness()
    h.save = lambda: (PRIVATE / "checkpoint.json").write_text(
        json.dumps(h.report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    original = json.loads((PRIVATE / "integration.json").read_text(encoding="utf-8"))
    auth = h.call(
        "POST",
        "/api/auth/login",
        json=json.loads((PRIVATE / "test-account.json").read_text(encoding="utf-8")),
    )
    h.client.headers["Authorization"] = "Bearer " + auth["token"]
    worker_action("stop")
    stopped = True
    try:
        chat = h.call(
            "POST", f"/api/courses/{original['course']}/conversations", json={"title": "真实检查点恢复验收"}
        )["id"]
        job = h.call(
            "POST",
            f"/api/conversations/{chat}/messages",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={"question": "缓存没有命中时应该怎样读取数据？"},
        )
        deadline = time.monotonic() + 40
        while h.call("GET", "/api/jobs/" + job["id"])["state"] != "READY":
            if time.monotonic() > deadline:
                raise TimeoutError("MQ readiness")
            time.sleep(1)
        with (PRIVATE / "checkpoint-crash.log").open("wb") as output:
            child = subprocess.run(
                [sys.executable, str(ROOT / "scripts/checkpoint_check.py"), "--crash", job["id"]],
                stdout=output,
                stderr=output,
                timeout=120,
            )
        h.check("real inference child terminated before completion", child.returncode == 23)
        phase = json.loads((PRIVATE / "checkpoint-precrash.json").read_text(encoding="utf-8"))
        before = h.call("GET", f"/api/jobs/{job['id']}/usage")
        h.check("real inference calls were recorded before crash", len(before) > 0)
        h.check(
            "Java task remains running after saved result crash",
            h.call("GET", "/api/jobs/" + job["id"])["state"] == "RUNNING",
        )
        worker_action("start")
        stopped = False
        h.wait(job, 160)
        final = h.call("GET", "/api/jobs/" + job["id"])
        after = h.call("GET", f"/api/jobs/{job['id']}/usage")
        h.check(
            "new worker generation takes over crashed reasoning",
            final["generation"] > phase["generation"] and final["attempts"] == 2,
        )
        h.check("persisted result reused without another model call", len(after) == len(before))
        messages = h.call("GET", f"/api/conversations/{chat}/messages")
        h.check(
            "recovery publishes exactly one assistant answer",
            len(messages) == 2 and sum(m["role"] == "assistant" for m in messages) == 1,
        )
        h.report["calls_before"] = len(before)
        h.report["calls_after"] = len(after)
        h.report["job"] = job["id"]
        h.save()
    finally:
        if stopped:
            worker_action("start")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--crash":
        crash(sys.argv[2])
    else:
        main()

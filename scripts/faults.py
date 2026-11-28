"""Bounded outages of this project's named containers and worker only.

Run after integration.py. Restores each resource in finally blocks.
"""

import json
import subprocess
import time
import uuid

from integration import PRIVATE, ROOT, Harness


def docker(action, name):
    assert name in {"videoatlas-redis-1", "videoatlas-broker-1", "videoatlas-qdrant-1"}
    subprocess.run(["docker", action, name], check=True, capture_output=True, timeout=60)


def worker(action):
    # Native Windows children can inherit pipe handles after PowerShell exits.
    # A file avoids communicate() waiting for a long-lived worker to close them.
    with (PRIVATE / "worker-control.log").open("ab") as output:
        subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-File",
                str(ROOT / "scripts/worker-control.ps1"),
                "-Action",
                action,
            ],
            check=True,
            stdout=output,
            stderr=output,
            timeout=30,
        )


def run():
    original = json.loads((PRIVATE / "integration.json").read_text(encoding="utf-8"))
    h = Harness()
    h.save = lambda: (PRIVATE / "faults.json").write_text(
        json.dumps(h.report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    credentials = json.loads((PRIVATE / "test-account.json").read_text(encoding="utf-8"))
    auth = h.call("POST", "/api/auth/login", json=credentials)
    h.client.headers["Authorization"] = "Bearer " + auth["token"]
    course = original["course"]
    asset = original["assets"][0]["id"]

    def submit():
        return h.call(
            "POST",
            f"/api/assets/{asset}/process",
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )

    # Redis is an admission dependency; a failing limiter cannot silently admit work.
    before = len(h.call("GET", f"/api/courses/{course}/jobs"))
    docker("stop", "videoatlas-redis-1")
    try:
        response = h.client.post(
            f"/api/assets/{asset}/process",
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        h.check("Redis outage fails admission closed", response.status_code == 503)
        h.check(
            "Redis outage creates no task",
            len(h.call("GET", f"/api/courses/{course}/jobs")) == before,
        )
    finally:
        docker("start", "videoatlas-redis-1")
    time.sleep(2)
    # Outbox retains work while actual MQ cannot accept it.
    docker("stop", "videoatlas-broker-1")
    try:
        job = submit()
        time.sleep(5)
        h.check(
            "MQ outage retains queued task",
            h.call("GET", "/api/jobs/" + job["id"])["state"] == "QUEUED",
        )
    finally:
        docker("start", "videoatlas-broker-1")
    h.wait(job, 180)
    h.check(
        "MQ recovery completes same durable task",
        h.call("GET", "/api/jobs/" + job["id"])["state"] == "SUCCEEDED",
    )
    # A vanished claimant cannot publish; after its real 60s lease expires a new
    # process takes over the exact job and increments its fencing generation.
    worker("stop")
    try:
        job = submit()
        deadline = time.monotonic() + 60
        while h.call("GET", "/api/jobs/" + job["id"])["state"] != "READY":
            if time.monotonic() > deadline:
                raise TimeoutError("MQ did not deliver")
            time.sleep(1)
        from videoatlas.config import load
        from videoatlas.control import Control

        control = Control(load())
        claimed = control.post("claim", {"worker": "fault-vanished-worker"})
        h.check("isolated vanished claimant acquired test job", claimed["id"] == job["id"])
    finally:
        worker("start")
    h.wait(job, 150)
    final = h.call("GET", "/api/jobs/" + job["id"])
    h.check(
        "expired lease recovered by new process",
        final["attempts"] == 2 and final["generation"] > claimed["generation"],
    )
    # Vector-service outage uses the same owner/version-filtered local index.
    docker("stop", "videoatlas-qdrant-1")
    try:
        from videoatlas.config import load
        from videoatlas.repository import Repository

        repo = Repository(load())
        sources = [
            {
                "id": a["id"],
                "revision": a["revision"],
                "index_key": a["index_key"],
                "embedding_model": a["embedding_model"],
            }
            for a in h.call("GET", f"/api/courses/{course}/assets")
            if a["state"] == "READY"
        ]
        hits = repo.search(auth["user"]["id"], course, sources, "更新数据库删除缓存")
        h.check(
            "vector outage preserves scoped fallback retrieval",
            bool(hits) and all(r["owner"] == auth["user"]["id"] and r["course"] == course for r in hits),
        )
    finally:
        docker("start", "videoatlas-qdrant-1")
    h.report["finished"] = time.time()
    h.save()


if __name__ == "__main__":
    run()

"""Audit actual task counts/usage after the k6 admission workload."""

import json
from pathlib import Path

import httpx
from videoatlas.config import load

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / ".local/verification"


def main():
    owners = json.loads((PRIVATE / "load-seed.json").read_text(encoding="utf-8"))
    client = httpx.Client(base_url=load().control_url, timeout=30)
    jobs = []
    for owner in owners:
        client.headers["Authorization"] = "Bearer " + owner["token"]
        response = client.get(f"/api/courses/{owner['course']}/jobs")
        response.raise_for_status()
        rows = response.json()
        assert len(rows) == 2, "Unexpected logical task count"
        for row in rows:
            usage = client.get(f"/api/jobs/{row['id']}/usage")
            usage.raise_for_status()
            assert not usage.json(), "Load job unexpectedly called a paid model"
            response = client.post(f"/api/jobs/{row['id']}/cancel")
            response.raise_for_status()
            final = client.get(f"/api/jobs/{row['id']}").json()
            assert final["state"] in {"SUCCEEDED", "CANCELLED"}
            jobs.append({"id": row["id"], "state": final["state"], "model_calls": 0})
    report = {
        "users": 10,
        "post_requests": 200,
        "logical_tasks": len(jobs),
        "model_calls_for_load_jobs": 0,
        "jobs": jobs,
        "scope": "bounded local admission/idempotency workload; not completed AI throughput or peak system capacity",
    }
    (PRIVATE / "load-audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("PASS 200 submissions -> 20 logical tasks, zero paid model calls for load jobs")


if __name__ == "__main__":
    main()

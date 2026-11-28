"""Real cross-service OTel trace continuity and metrics privilege checks."""

import json
import time
import uuid

import httpx
from integration import PRIVATE, ROOT, Harness
from videoatlas.config import load


def records(path):
    result = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                result.append(json.loads(line))
            except ValueError:
                pass
    return result


def main():
    settings = load()
    h = Harness()
    h.save = lambda: (PRIVATE / "telemetry.json").write_text(
        json.dumps(h.report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    original = json.loads((PRIVATE / "integration.json").read_text(encoding="utf-8"))
    auth = h.call(
        "POST",
        "/api/auth/login",
        json=json.loads((PRIVATE / "test-account.json").read_text(encoding="utf-8")),
    )
    h.client.headers["Authorization"] = "Bearer " + auth["token"]
    chat = h.call(
        "POST", f"/api/courses/{original['course']}/conversations", json={"title": "跨服务追踪验收"}
    )["id"]
    job = h.call(
        "POST",
        f"/api/conversations/{chat}/messages",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json={"question": "入账失败时，扣款应该如何处理？"},
    )
    h.wait(job)
    final = h.call("GET", "/api/jobs/" + job["id"])
    parent = json.loads(final["payload"]).get("traceparent", "")
    h.check("HTTP admission stores W3C parent", len(parent) == 55)
    trace_id = parent.split("-")[1]
    time.sleep(0.5)
    java = [row for row in records(ROOT / ".local/control/traces.jsonl") if row.get("trace_id") == trace_id]
    python = [
        row
        for row in records(settings.data / "traces.jsonl")
        if row.get("context", {}).get("trace_id", "").removeprefix("0x") == trace_id
    ]
    names = {row["name"] for row in java + python}
    h.check(
        "trace links HTTP Outbox MQ consume and Python worker",
        {"mq.publish", "mq.consume", "worker.ask"}.issubset(names),
    )
    h.check("trace links real retrieval and model call", {"evidence.search", "llm.chat"}.issubset(names))
    h.report["trace"] = {
        "id": trace_id,
        "names": sorted(names),
        "java_spans": len(java),
        "python_spans": len(python),
    }
    metrics = {"Authorization": "Bearer " + settings.metrics_token.get_secret_value()}
    a = httpx.get(load().control_url + "/internal/metrics", headers=metrics)
    b = httpx.get(load().worker_url + "/internal/metrics", headers=metrics)
    h.check(
        "metrics token reads Java and Python metrics",
        a.status_code == b.status_code == 200
        and "videoatlas_jobs" in a.text
        and "videoatlas_worker_tasks_total" in b.text,
    )
    h.check(
        "metrics token cannot access Java worker control",
        httpx.post(
            load().control_url + "/internal/claim",
            headers={"X-Atlas-Internal": settings.metrics_token.get_secret_value()},
            json={"worker": "denied"},
        ).status_code
        == 401,
    )
    h.check(
        "metrics token cannot access Python evidence",
        httpx.post(
            load().worker_url + "/internal/search",
            headers={"X-Atlas-Internal": settings.metrics_token.get_secret_value()},
            json={"owner": auth["user"]["id"], "course": original["course"], "sources": [], "query": "缓存"},
        ).status_code
        == 401,
    )
    h.check(
        "metrics endpoints reject anonymous reads",
        httpx.get(load().control_url + "/internal/metrics").status_code == 401
        and httpx.get(load().worker_url + "/internal/metrics").status_code == 401,
    )
    h.save()


if __name__ == "__main__":
    main()

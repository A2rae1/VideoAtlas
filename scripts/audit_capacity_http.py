"""Check logical-task quota, idempotent replay and retry capacity without a worker/provider."""

import json
import socket
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json

root = Path(__file__).resolve().parents[2]
directory = root / "项目八股/审查/2026-11-20/第十一轮"
target = directory / "任务配额与重试真实探针.json"
if target.exists():
    raise ValueError("Preserve existing quota evidence")
settings = load()
registry = json.loads((root / "VideoAtlas/.local/processes.json").read_text(encoding="utf-8-sig"))
assert not any(entry.get("role") == "worker" for entry in registry), "Use ControlOnly mode"
address = urlsplit(settings.worker_url)
assert address.hostname == "127.0.0.1"
with socket.socket() as probe:
    # An HTTP timeout is not proof that the worker is absent. Require a free port.
    probe.bind((address.hostname, address.port))
corpus = json.loads((directory.parent / "W3C课程清单.json").read_text(encoding="utf-8"))
credentials = json.loads(
    (root / "VideoAtlas/.local/verification/optimization-r1-account.json").read_text(encoding="utf-8")
)
with httpx.Client(base_url=settings.control_url + "/api/", timeout=20) as client:

    def call(method, path, **kwargs):
        r = client.request(method, path, **kwargs).raise_for_status()
        return r.json() if r.content else None

    client.headers["Authorization"] = "Bearer " + call("POST", "auth/login", json=credentials)["token"]
    budget = call("GET", "budget")
    chat = call(
        "POST",
        f"courses/{corpus['course']}/conversations",
        json={"title": "R11 quota fixture", "assetId": corpus["assets"]["captions"]},
    )
    path = f"conversations/{chat['id']}/messages"
    keys, jobs = [], []
    try:
        for index in range(8):
            key = "quota-" + uuid.uuid4().hex
            keys.append(key)
            jobs.append(
                call(
                    "POST",
                    path,
                    json={"question": "配额探针 " + str(index)},
                    headers={"Idempotency-Key": key},
                )
            )
        replay = call("POST", path, json={"question": "配额探针 0"}, headers={"Idempotency-Key": keys[0]})
        assert replay["id"] == jobs[0]["id"]
        overflow = client.post(
            path, json={"question": "overflow"}, headers={"Idempotency-Key": uuid.uuid4().hex}
        )
        assert overflow.status_code == 409, overflow.text
        for job in jobs:
            call("POST", f"jobs/{job['id']}/cancel")
        retries = [call("POST", f"jobs/{job['id']}/retry") for job in jobs]
        overflow_retry = client.post(
            path, json={"question": "retry overflow"}, headers={"Idempotency-Key": uuid.uuid4().hex}
        )
        assert overflow_retry.status_code == 409, overflow_retry.text
        assert budget == call("GET", "budget")
        atomic_json(
            target,
            {
                "scope": __doc__,
                "created": 8,
                "idempotent_replay_same_job": True,
                "ninth_status": 409,
                "cancel_then_retry": len(retries),
                "ninth_after_retry_status": 409,
                "provider_calls": 0,
                "budget_unchanged": True,
                "job_ids": [j["id"] for j in jobs],
            },
        )
    finally:
        for job in jobs:
            client.post(f"jobs/{job['id']}/cancel").raise_for_status()
    print("Quota probe passed: eight active jobs, replay, cancellation/retry; no paid calls")

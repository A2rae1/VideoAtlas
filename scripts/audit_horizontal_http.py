"""Transport, terminal SSE replay and cancellation/budget race probes; never call a paid provider."""

import argparse
import hashlib
import json
import time
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
from videoatlas.config import load
from videoatlas.control import Control, Lease, LeaseLost
from videoatlas.files import atomic_json
from videoatlas.llm import Model

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("phase", choices=["before", "after"])
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
directory = root / "项目八股/审查/2026-11-20/第十一轮"
directory.mkdir(parents=True, exist_ok=True)
target = directory / ("横向真实探针_" + args.phase + ".json")
if target.exists():
    raise ValueError("Preserve previous evidence")
settings = load()
corpus = json.loads((directory.parent / "W3C课程清单.json").read_text(encoding="utf-8"))
credentials = json.loads(
    (root / "VideoAtlas/.local/verification/optimization-r1-account.json").read_text(encoding="utf-8")
)
control = Control(settings)
worker = "horizontal-" + uuid.uuid4().hex
report = {"scope": __doc__, "phase": args.phase, "paid_provider_calls": 0}
with httpx.Client(base_url=settings.control_url + "/api/", timeout=40) as client:

    def call(method, path, **kwargs):
        r = client.request(method, path, **kwargs).raise_for_status()
        return r.json() if r.content else None

    client.headers["Authorization"] = "Bearer " + call("POST", "auth/login", json=credentials)["token"]
    report["budget_before"] = call("GET", "budget")
    if args.phase == "before":
        content = b"transport-probe-" * ((5 * 1024**2) // 16 + 4000)
        # Fixed 6 MiB transport fixture, intentionally not a decodable video.
        content = (content * 2)[: 6 * 1024**2]
        upload = call(
            "POST",
            "uploads",
            json={
                "courseId": corpus["course"],
                "name": "transport-probe.mp4",
                "kind": "VIDEO",
                "size": len(content),
                "parts": 2,
                "sha256": hashlib.sha256(content).hexdigest(),
            },
        )

        def part(index, data, digest=None):
            return client.put(
                f"uploads/{upload['id']}/parts/{index}",
                content=data,
                headers={
                    "X-Content-SHA256": digest or hashlib.sha256(data).hexdigest(),
                    "Content-Type": "application/octet-stream",
                },
            )

        first = content[: 5 * 1024**2]
        part(0, first).raise_for_status()
        incomplete = client.post(f"uploads/{upload['id']}/complete").status_code
        part(0, first).raise_for_status()
        before_parts = len(call("GET", f"uploads/{upload['id']}")["parts"])
        tail = content[len(first) :]
        bad = part(1, tail, "0" * 64).status_code
        part(1, tail).raise_for_status()
        asset = call("POST", f"uploads/{upload['id']}/complete")
        again = call("POST", f"uploads/{upload['id']}/complete")
        playback = call("POST", f"assets/{asset['id']}/playback")
        chunk = client.get(
            settings.control_url + playback["url"], headers={"Range": "bytes=0-31"}
        ).raise_for_status()
        assert incomplete == 409 and before_parts == 1 and bad == 400 and again["id"] == asset["id"]
        assert chunk.status_code == 206 and chunk.content == content[:32]
        report["upload"] = {
            "bytes": len(content),
            "asset_id": asset["id"],
            "missing_part_status": incomplete,
            "duplicate_part_count": before_parts,
            "bad_digest_status": bad,
            "idempotent_complete": True,
            "range_status": chunk.status_code,
            "range_bytes_match": True,
            "scope": "transport fixture, not media decoding",
        }
        atomic_json(target, report)

    def create_claim(label):
        chat = call(
            "POST",
            f"courses/{corpus['course']}/conversations",
            json={"title": label, "assetId": corpus["assets"]["captions"]},
        )
        submitted = call(
            "POST",
            f"conversations/{chat['id']}/messages",
            json={"question": "无模型调用的工程探针 " + label},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        deadline = time.monotonic() + 40
        while call("GET", f"jobs/{submitted['id']}")["state"] == "QUEUED":
            if time.monotonic() > deadline:
                raise TimeoutError("Dispatch stalled")
            time.sleep(0.2)
        job = control.post("claim", {"worker": worker, "kinds": ["ASK"]})
        assert job["id"] == submitted["id"], "No background workers/other jobs may claim this probe"
        return job

    job = create_claim("SSE pagination")
    with Lease(control, job, worker) as lease:
        for index in range(350):
            lease.event("token", {"text": ".", "probe_index": index})
        control.post(
            f"jobs/{job['id']}/complete",
            lease.credentials()
            | {
                "result": {
                    "answer": "仅用于事件完整性验收，没有模型调用。",
                    "answer_type": "insufficient",
                    "citations": [],
                    "questions": [],
                }
            },
        )
    raw = client.get(f"jobs/{job['id']}/events").raise_for_status().text
    probes, ids, terminal = [], [], False
    for line in raw.splitlines():
        if line.startswith("id:"):
            ids.append(int(line[3:].strip()))
        if line.startswith("data:"):
            body = json.loads(line[5:].strip())
            if "probe_index" in body:
                probes.append(body["probe_index"])
            terminal |= body.get("state") == "SUCCEEDED"
    report["sse"] = {
        "job_id": job["id"],
        "published_probes": 350,
        "received_probes": len(probes),
        "total_received_events": len(ids),
        "terminal_seen": terminal,
        "ordered_unique": probes == sorted(set(probes)),
        "all_probes": probes == list(range(350)),
        "cursor": max(ids, default=0),
    }
    # A second page from the interrupted cursor must never repeat an event.
    resume = (
        client.get(f"jobs/{job['id']}/events", params={"after": ids[min(149, len(ids) - 1)]})
        .raise_for_status()
        .text
    )
    resume_ids = [int(x[3:].strip()) for x in resume.splitlines() if x.startswith("id:")]
    report["sse"]["resume_received"] = len(resume_ids)
    report["sse"]["resume_after_cursor_only"] = all(x > ids[min(149, len(ids) - 1)] for x in resume_ids)
    atomic_json(target, report)

    job = create_claim("cancel before reservation")
    call("POST", f"jobs/{job['id']}/cancel")
    before = call("GET", "budget")
    response = control.client.post(
        "/internal/budget/reserve",
        json={
            "job": job["id"],
            "model": settings.deepseek_model,
            "worker": worker,
            "generation": job["generation"],
        },
    )
    report["cancelled_reserve"] = {
        "status": response.status_code,
        "upper_before": before["upper_cny"],
        "upper_after_attempt": call("GET", "budget")["upper_cny"],
    }
    if response.is_success:
        control.post("budget/settle", {"call": response.json()["call"], "not_sent": True})
        report["cancelled_reserve"]["manual_unsent_cleanup"] = True
    atomic_json(target, report)

    job = create_claim("cancel after reservation")

    class CancelAfterReserve(Control):
        def post(self, path, body):
            result = super().post(path, body)
            if path == "budget/reserve":
                call("POST", f"jobs/{job['id']}/cancel")
            return result

    hooked = CancelAfterReserve(settings)
    with Lease(hooked, job, worker) as lease:
        with patch("videoatlas.llm.httpx.Client", side_effect=AssertionError("Provider must not start")):
            try:
                Model(settings, lease)._chat_once([{"role": "user", "content": "test"}], None, False, False)
            except LeaseLost:
                pass
            else:
                raise AssertionError("Cancellation should fence pre-send execution")
    usage = call("GET", f"jobs/{job['id']}/usage")
    assert len(usage) == 1
    report["presend_race"] = {
        "job_id": job["id"],
        "call_state_before_cleanup": usage[0]["state"],
        "call_upper": usage[0]["upper_cny"],
        "provider_started": False,
        "requires_manual_cleanup": usage[0]["state"] == "RESERVED",
    }
    if usage[0]["state"] == "RESERVED":
        control.post("budget/settle", {"call": usage[0]["id"], "not_sent": True})
    report["budget_after"] = call("GET", "budget")
    assert report["budget_before"]["upper_cny"] == report["budget_after"]["upper_cny"]
    atomic_json(target, report)
    if args.phase == "after":
        assert report["sse"]["all_probes"] and report["sse"]["terminal_seen"]
        assert report["cancelled_reserve"]["status"] == 409
        assert not report["presend_race"]["requires_manual_cleanup"]
    print(args.phase, "horizontal probes complete; paid provider calls=0")

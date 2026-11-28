"""Run fixed ASK cases through real jobs/worker with standard vs thinking profiles.

ControlOnly startup is required. No expected facts enter model requests, no raw
reasoning enters the report. A separate conservative-spend guard caps this probe.
"""

import argparse
import hashlib
import json
import socket
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json
from videoatlas.worker import Worker


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("plan", type=Path)
    cli.add_argument("manifest", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--budget-limit", type=float, default=8)
    args = cli.parse_args()
    if args.output.exists() or not 0 < args.budget_limit <= 10:
        raise ValueError("Need fresh evidence and a bounded diagnostic budget")
    project = Path(__file__).resolve().parents[1]
    private = project / ".local"
    registry = json.loads((private / "processes.json").read_text(encoding="utf-8-sig"))
    if any(p["role"] == "worker" for p in registry):
        raise ValueError("Require ControlOnly startup")
    settings = load()
    endpoint = urlparse(settings.worker_url)
    with socket.socket() as listener:
        listener.bind((endpoint.hostname or "127.0.0.1", endpoint.port or 8097))
    plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    corpus = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    assert plan["source_hashes"] == corpus["source_hashes"]
    report = {
        "scope": __doc__,
        "dataset_sha256": hashlib.sha256(args.plan.read_bytes()).hexdigest(),
        "source_hashes": plan["source_hashes"],
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "budget_limit_delta_cny": args.budget_limit,
        "results": [],
    }
    worker = Worker(settings)
    warm_begin = time.perf_counter()
    worker.repo.repository.embed("诊断预热")
    report["local_embedding_warmup_seconds"] = round(time.perf_counter() - warm_begin, 3)
    with httpx.Client(base_url=settings.control_url + "/api/", timeout=40) as client:

        def call(method, endpoint, **kwargs):
            return client.request(method, endpoint, **kwargs).raise_for_status().json()

        creds = json.loads((private / "verification/optimization-r1-account.json").read_text("utf-8"))
        client.headers["Authorization"] = "Bearer " + call("POST", "auth/login", json=creds)["token"]
        report["budget_before"] = call("GET", "budget")
        original_post = worker.control.post

        def guarded_post(path, body):
            if path == "budget/reserve":
                reserve = 1 if body.get("profile", "standard") == "standard" else 2
                current = float(call("GET", "budget")["upper_cny"])
                if current - float(report["budget_before"]["upper_cny"]) + reserve > args.budget_limit:
                    raise RuntimeError("DIAGNOSTIC_BUDGET_STOP")
            return original_post(path, body)

        worker.control.post = guarded_post
        atomic_json(args.output, report)
        for index, case in enumerate(plan["cases"]):
            for enabled in [False, True] if index % 2 == 0 else [True, False]:
                worker.settings = settings.model_copy(update={"deepseek_thinking": enabled})
                profile = worker.settings.llm_profile
                chat = call(
                    "POST",
                    f"courses/{corpus['course']}/conversations",
                    json={
                        "title": "R15 mode comparison " + case["id"],
                        "assetId": corpus["assets"].get(case.get("source")),
                    },
                )
                begin = time.perf_counter()
                created = call(
                    "POST",
                    f"conversations/{chat['id']}/messages",
                    json={"question": case["question"]},
                    headers={"Idempotency-Key": "r15-" + chat["id"]},
                )
                deadline = time.monotonic() + 40
                while created["state"] == "QUEUED" and time.monotonic() < deadline:
                    time.sleep(0.3)
                    created = call("GET", f"jobs/{created['id']}")
                if created["state"] != "READY":
                    raise RuntimeError("Comparison task was not dispatched")
                job = worker.control.post("claim", {"worker": worker.identity, "kinds": ["ASK"]})
                if not job or job["id"] != created["id"]:
                    raise RuntimeError("Another task claimed; not executed; let its lease expire")
                worker.execute(job)
                final = call("GET", f"jobs/{job['id']}")
                usage = call("GET", f"jobs/{job['id']}/usage")
                result = json.loads(final["result"]) if final.get("result") else {}
                raw_events = client.get(f"jobs/{job['id']}/events").raise_for_status().text
                events, kind = [], ""
                for line in raw_events.splitlines():
                    if line.startswith("event:"):
                        kind = line[6:].strip()
                    if line.startswith("data:") and kind in {"tool", "warning"}:
                        events.append({"kind": kind, "body": json.loads(line[5:].strip())})
                report["results"].append(
                    {
                        "id": case["id"],
                        "source": case.get("source"),
                        "profile": profile,
                        "job_id": job["id"],
                        "state": final["state"],
                        "error": final.get("error_code"),
                        "elapsed_seconds": round(time.perf_counter() - begin, 3),
                        "answer_type": result.get("answer_type"),
                        "answer": result.get("answer"),
                        "citations": result.get("citations", []),
                        "tool_events": events,
                        "provider_calls": len(usage),
                        "token_usage": usage,
                    }
                )
                report["budget_after"] = call("GET", "budget")
                atomic_json(args.output, report)
                print(case["id"], profile, final["state"], len(usage), flush=True)
                if final["state"] != "SUCCEEDED":
                    raise RuntimeError("Retain failed comparison before proceeding")


if __name__ == "__main__":
    main()

"""Replay saved drafts at the post-generation boundary using real fenced/model calls.

This is fault injection, not a fresh end-to-end QA score. Run with the native
worker stopped; every newly created private task retains authoritative billing.
"""

import argparse
import hashlib
import json
import time
import uuid
from pathlib import Path

import httpx
from langgraph.checkpoint.sqlite import SqliteSaver
from videoatlas.agent import Agent
from videoatlas.config import load
from videoatlas.control import Control, Lease
from videoatlas.files import atomic_json
from videoatlas.llm import Model
from videoatlas.repository import Repository


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    if args.report.exists():
        raise ValueError("Choose a new report path; preserve old evidence")
    settings = load()
    root = Path(__file__).resolve().parents[2]
    private = root / "VideoAtlas/.local/verification"
    plan_raw = args.plan.read_bytes()
    plan = json.loads(plan_raw.decode("utf-8-sig"))
    worker = "review-replay-" + uuid.uuid4().hex
    control, repo = Control(settings), Repository(settings)
    report = {
        "answer_review_enabled": settings.answer_review_enabled,
        "worker_sha256": hashlib.sha256(
            b"".join(
                file.read_bytes()
                for file in sorted((root / "VideoAtlas/worker/src/videoatlas").glob("*.py"))
                + sorted((root / "VideoAtlas/worker/src/videoatlas/skills").glob("*.json"))
            )
        ).hexdigest(),
        "scope": "Saved-draft fault injection; real source read/model/lease/completion; not fresh QA",
        "plan_sha256": hashlib.sha256(plan_raw).hexdigest(),
        "results": [],
    }
    with httpx.Client(base_url=settings.control_url + "/api/", timeout=40) as client:

        def call(method, endpoint, **kwargs):
            return client.request(method, endpoint, **kwargs).raise_for_status().json()

        credentials = json.loads((private / "optimization-r1-account.json").read_text(encoding="utf-8"))
        client.headers["Authorization"] = "Bearer " + call("POST", "auth/login", json=credentials)["token"]
        report["budget_before"] = call("GET", "budget")
        atomic_json(args.report, report)
        for case in plan["cases"]:
            saved_raw = (root / case["saved_report"]).read_bytes()
            saved = next(row for row in json.loads(saved_raw)["results"] if row["id"] == case["case_id"])
            corpus = json.loads((root / case["corpus"]).read_text(encoding="utf-8-sig"))
            dataset = json.loads((root / case["dataset"]).read_text(encoding="utf-8-sig"))
            question = next(row["question"] for row in dataset["cases"] if row["id"] == case["case_id"])
            selected = (
                corpus.get("assets", {}).get(saved.get("source")) if "assets" in corpus else corpus["asset"]
            )
            chat = call(
                "POST",
                f"courses/{corpus['course']}/conversations",
                json={"title": "已保存答复回放 " + case["case_id"], "assetId": selected},
            )
            created = call(
                "POST",
                f"conversations/{chat['id']}/messages",
                json={"question": question},
                headers={"Idempotency-Key": "review-replay-" + chat["id"]},
            )
            deadline = time.monotonic() + 40
            while created["state"] == "QUEUED" and time.monotonic() < deadline:
                time.sleep(0.5)
                created = call("GET", f"jobs/{created['id']}")
            if created["state"] != "READY":
                raise RuntimeError("Replay did not reach READY")
            job = control.post("claim", {"worker": worker, "kinds": ["ASK"]})
            if not job or job["id"] != created["id"]:
                raise RuntimeError("Unexpected queue task; no other task executed; let its lease expire")
            payload = json.loads(job["payload"])
            citations = saved.get("citations", [])
            keys = list(dict.fromkeys(row["key"] for row in citations))
            rows = repo.read(payload["owner"], payload["course"], payload["sources"], keys)
            initial = {
                "question": question,
                "mode": "ASK",
                "rounds": 3,
                "seen": {row["key"]: row for row in rows},
                "cycle": [],
                "result": {},
                "coverage_checked": case.get("prior_coverage_checked", False),
                "response": {
                    "content": json.dumps(
                        {
                            "answer": saved["answer"],
                            "answer_type": saved["answer_type"],
                            "citations": citations,
                        }
                    )
                },
            }
            started = time.monotonic()
            with Lease(control, job, worker) as lease:
                try:
                    agent = Agent(
                        repo,
                        Model(settings, lease),
                        lease,
                        payload,
                        review_enabled=settings.answer_review_enabled,
                    )
                    with SqliteSaver.from_conn_string(str(private / "answer-review-replay.sqlite3")) as saver:
                        graph = agent.build(saver)
                        config = {"configurable": {"thread_id": job["id"]}, "recursion_limit": 30}
                        graph.update_state(config, initial, as_node="reason")
                        final = graph.invoke(None, config, durability="sync")
                    lease.ensure()
                    result = final["result"]
                    control.post(f"jobs/{job['id']}/complete", lease.credentials() | {"result": result})
                    report["results"].append(
                        {
                            "id": case["case_id"],
                            "saved_report_sha256": hashlib.sha256(saved_raw).hexdigest(),
                            "prior_coverage_checked": initial["coverage_checked"],
                            "initial_type": saved["answer_type"],
                            "job_id": job["id"],
                            "review": final.get("review"),
                            "coverage_checked": final.get("coverage_checked", False),
                            "answer_type": result["answer_type"],
                            "answer": result["answer"],
                            "citations": result["citations"],
                            "elapsed_seconds": round(time.monotonic() - started, 3),
                            "usage": call("GET", f"jobs/{job['id']}/usage"),
                        }
                    )
                except Exception:
                    control.post(
                        f"jobs/{job['id']}/fail", lease.credentials() | {"code": "ANSWER_REPLAY_FAILED"}
                    )
                    raise
            report["budget_after"] = call("GET", "budget")
            atomic_json(args.report, report)
            print(case["case_id"], final.get("review", {}).get("verdict"), result["answer_type"], flush=True)


if __name__ == "__main__":
    main()

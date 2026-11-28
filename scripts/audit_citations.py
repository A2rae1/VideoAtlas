"""Run the selected long-video checks against the existing authorized test course."""

import argparse
import hashlib
import json
import time
from pathlib import Path

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--ids", nargs="+")
    parser.add_argument(
        "--corpus-manifest", type=Path, help="A separately ingested, hash-checked evaluation course"
    )
    parser.add_argument(
        "--same-conversation", action="store_true", help="Run the questions as an ordered follow-up sequence"
    )
    args = parser.parse_args()
    if args.report.exists():
        raise ValueError("Preserve existing evidence; choose a new report filename")
    raw = args.dataset.read_bytes()
    dataset = json.loads(raw.decode("utf-8-sig"))
    project = Path(__file__).resolve().parents[1]
    private = project / ".local/verification"
    original = json.loads(
        (args.corpus_manifest or private / "optimization-r1-live.json").read_text(encoding="utf-8")
    )
    identity_key = "source_hashes" if "source_hashes" in dataset else "source_sha256"
    if dataset[identity_key] != original[identity_key]:
        raise ValueError("Dataset and test course use different video inputs")
    if args.same_conversation and len({case.get("source") for case in dataset["cases"]}) > 1:
        raise ValueError("A follow-up sequence must retain the same selected source scope")
    credentials = json.loads((private / "optimization-r1-account.json").read_text(encoding="utf-8"))
    source = project / "worker/src/videoatlas"
    files = sorted(source.glob("*.py")) + sorted((source / "skills").glob("*.json"))
    code_hash = hashlib.sha256(b"".join(file.read_bytes() for file in files)).hexdigest()
    with httpx.Client(base_url=load().control_url + "/api/", timeout=40) as client:

        def call(method, endpoint, **kwargs):
            return client.request(method, endpoint, **kwargs).raise_for_status().json()

        identity = call("POST", "auth/login", json=credentials)
        client.headers["Authorization"] = "Bearer " + identity["token"]
        report = {
            "dataset_sha256": hashlib.sha256(raw).hexdigest(),
            identity_key: dataset[identity_key],
            "worker_sha256": code_hash,
            "answer_review_enabled": load().answer_review_enabled,
            "conversation_mode": "follow_up" if args.same_conversation else "single_turn",
            "budget_before": call("GET", "budget"),
            "results": [],
        }
        atomic_json(args.report, report)
        chat = None
        for case in dataset["cases"]:
            if args.ids and case["id"] not in args.ids:
                continue
            if chat is None or not args.same_conversation:
                chat = call(
                    "POST",
                    f"courses/{original['course']}/conversations",
                    json={
                        "title": "证据复核 " + case["id"],
                        "assetId": original["assets"].get(case.get("source"))
                        if "assets" in original
                        else original["asset"],
                    },
                )
            started = time.monotonic()
            job = call(
                "POST",
                f"conversations/{chat['id']}/messages",
                json={"question": case["question"]},
                headers={"Idempotency-Key": "citation-" + chat["id"] + "-" + case["id"]},
            )
            while job["state"] not in {"FAILED", "SUCCEEDED", "CANCELLED"}:
                if time.monotonic() - started > 240:
                    call("POST", f"jobs/{job['id']}/cancel")
                    raise TimeoutError(case["id"])
                time.sleep(1)
                job = call("GET", f"jobs/{job['id']}")
            result = json.loads(job["result"]) if job["result"] else {}
            usage = call("GET", f"jobs/{job['id']}/usage")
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
                    "category": case.get("category"),
                    "job_id": job["id"],
                    "conversation_id": chat["id"],
                    "state": job["state"],
                    "error": job["error_code"],
                    "elapsed_seconds": round(time.monotonic() - started, 2),
                    "answer_type": result.get("answer_type"),
                    "answer": result.get("answer"),
                    "citations": result.get("citations", []),
                    "tool_events": events,
                    "provider_calls": len(usage),
                    "token_usage": [
                        {
                            k: v
                            for k, v in row.items()
                            if k
                            in {
                                "input",
                                "output",
                                "prompt_tokens",
                                "completion_tokens",
                                "reasoning_tokens",
                                "call_profile",
                                "upper_cny",
                            }
                        }
                        for row in usage
                    ],
                }
            )
            atomic_json(args.report, report)
            print(case["id"], job["state"], result.get("answer_type"), len(usage), flush=True)
        report["budget_after"] = call("GET", "budget")
        atomic_json(args.report, report)


if __name__ == "__main__":
    main()

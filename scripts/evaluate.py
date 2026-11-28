"""Resumable live evaluation. Structural proxies and human judgment stay separate."""

import argparse
import hashlib
import json
import statistics
import time
from pathlib import Path

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / ".local/verification"


class Evaluation:
    def __init__(self, split, ids=None, report_name="evaluation.json"):
        self.split = split
        self.ids = set(ids.split(",")) if ids else None
        raw = (ROOT / "eval/cases.json").read_bytes()
        self.dataset = json.loads(raw)
        if Path(report_name).name != report_name or not report_name.endswith(".json"):
            raise ValueError("Report must be a JSON filename within the private verification directory")
        if self.ids and not self.ids <= {case["id"] for case in self.dataset["cases"]}:
            raise ValueError("Unknown evaluation case ID")
        self.path = PRIVATE / report_name
        integration = json.loads((PRIVATE / "integration.json").read_text(encoding="utf-8"))
        credentials = json.loads((PRIVATE / "test-account.json").read_text(encoding="utf-8"))
        self.client = httpx.Client(base_url=load().control_url, timeout=45)
        token = self.call("POST", "/api/auth/login", json=credentials)["token"]
        self.client.headers["Authorization"] = "Bearer " + token
        self.course = integration["course"]
        fingerprint = hashlib.sha256(raw).hexdigest()
        source = ROOT / "worker/src/videoatlas"
        files = sorted(source.glob("*.py")) + sorted((source / "skills").glob("*.json"))
        code_hash = hashlib.sha256(b"".join(p.name.encode() + p.read_bytes() for p in files)).hexdigest()
        self.run_key = "eval-" + code_hash[:10] + "-" + hashlib.sha256(report_name.encode()).hexdigest()[:6]
        if self.path.exists():
            self.report = json.loads(self.path.read_text(encoding="utf-8"))
            if (
                self.report["dataset_sha256"] != fingerprint
                or self.report["course"] != self.course
                or self.report["prompt_code_sha256"] != code_hash
            ):
                raise ValueError(
                    "Evaluation corpus changed: archive previous private report before a new run"
                )
        else:
            self.report = {
                "dataset_sha256": fingerprint,
                "prompt_code_sha256": code_hash,
                "course": self.course,
                "started": time.time(),
                "results": {},
                "budget_before": self.call("GET", "/api/budget"),
                "limits": self.dataset["limits"],
                "quality_review": "pending; automated checks are structural proxies",
                "selected_ids": sorted(self.ids) if self.ids else None,
            }
        self.save()

    def save(self):
        atomic_json(self.path, self.report)

    def call(self, method, path, **kwargs):
        for _attempt in range(35):
            response = self.client.request(method, path, **kwargs)
            if response.status_code == 429:
                time.sleep(2)
                continue
            response.raise_for_status()
            return response.json() if response.content else None
        raise TimeoutError("Admission remained rate-limited")

    def ask(self, chat, question, key):
        row = self.call(
            "POST",
            f"/api/conversations/{chat}/messages",
            json={"question": question},
            headers={"Idempotency-Key": key},
        )
        deadline = time.monotonic() + 360
        while row["state"] not in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            if time.monotonic() > deadline:
                self.call("POST", f"/api/jobs/{row['id']}/cancel")
                raise TimeoutError("Evaluation job deadline")
            time.sleep(1)
            row = self.call("GET", "/api/jobs/" + row["id"])
        usage = self.call("GET", f"/api/jobs/{row['id']}/usage")
        return row, usage

    def retrieval(self, case):
        response = self.call(
            "POST",
            "/api/mcp",
            headers={"MCP-Protocol-Version": "2025-06-18", "Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": case["id"],
                "method": "tools/call",
                "params": {
                    "name": "search_course",
                    "arguments": {"courseId": self.course, "query": case["question"]},
                },
            },
        )
        result = response["result"]
        return json.loads(result["content"][0]["text"]) if not result["isError"] else []

    def run_case(self, case):
        key = case["id"]
        saved = self.report["results"].setdefault(
            key,
            {
                "category": case["category"],
                "split": case["split"],
                "question": case["question"],
                "manual_review": None,
            },
        )
        if saved.get("finished"):
            return
        if "chat" not in saved:
            saved["chat"] = self.call(
                "POST", f"/api/courses/{self.course}/conversations", json={"title": "离线评测 " + key}
            )["id"]
            self.save()
        started = time.monotonic()
        if case["seed_question"] and "primer" not in saved:
            row, usage = self.ask(saved["chat"], case["seed_question"], self.run_key + "-" + key + "-primer")
            saved["primer"] = {"job": row["id"], "state": row["state"], "usage": usage}
            self.save()
        row, usage = self.ask(saved["chat"], case["question"], self.run_key + "-" + key)
        saved.update(
            job=row["id"],
            state=row["state"],
            error_code=row.get("error_code"),
            latency_seconds=round(time.monotonic() - started, 3),
            usage=usage,
        )
        if row["state"] == "SUCCEEDED":
            result = json.loads(row["result"])
            saved["result"] = result
            observed = {c["asset_name"] for c in result.get("citations", [])}
            groups = case["source_groups"]
            saved["answer_type_match"] = result.get("answer_type", "grounded") == case["expected_type"]
            saved["citation_source_group_recall"] = (
                sum(bool(observed.intersection(group)) for group in groups) / len(groups) if groups else None
            )
            saved["citation_nonempty"] = bool(result.get("citations"))
            hits = self.retrieval(case)
            found = {hit["asset_name"] for hit in hits[:6]}
            saved["asset_recall_at_6"] = (
                sum(bool(found.intersection(group)) for group in groups) / len(groups) if groups else None
            )
            events = self.client.get(f"/api/jobs/{row['id']}/events").text
            names = []
            calls = []
            for block in events.split("\n\n"):
                if "event:tool" in block.replace(" ", ""):
                    lines = [line[5:].strip() for line in block.splitlines() if line.startswith("data:")]
                    if lines:
                        data = json.loads("\n".join(lines))
                        names.append(data.get("name"))
                        calls.append(data)
            saved["observed_tools"] = names
            saved["tool_calls"] = calls
            allowed = {"search_evidence", "read_evidence", "list_sections"}
            if case["seed_question"]:
                allowed.add("read_recent_messages")
            saved["tool_selection_proxy"] = bool(names) and all(name in allowed for name in names)
        saved["finished"] = time.time()
        self.save()
        print(key, case["category"], row["state"], saved["latency_seconds"], flush=True)

    def run(self):
        for case in self.dataset["cases"]:
            if (self.ids is None or case["id"] in self.ids) and (
                self.split == "all" or case["split"] == self.split
            ):
                self.run_case(case)
        rows = [r for r in self.report["results"].values() if r.get("finished")]
        completed = [r for r in rows if r["state"] == "SUCCEEDED"]
        recalls = [r["asset_recall_at_6"] for r in completed if r.get("asset_recall_at_6") is not None]
        latencies = [r["latency_seconds"] for r in rows]
        all_usage = [u for r in rows for u in r.get("usage", []) + r.get("primer", {}).get("usage", [])]
        self.report["summary"] = {
            "finished_cases": len(rows),
            "succeeded_jobs": len(completed),
            "answer_type_matches": sum(r.get("answer_type_match", False) for r in rows),
            "mean_asset_recall_at_6": round(statistics.mean(recalls), 4) if recalls else None,
            "p50_seconds": round(statistics.median(latencies), 3) if latencies else None,
            "p95_seconds": round(statistics.quantiles(latencies, n=20, method="inclusive")[18], 3)
            if len(latencies) > 1
            else None,
            "prompt_tokens": sum((u.get("prompt_tokens") or 0) for u in all_usage),
            "completion_tokens": sum((u.get("completion_tokens") or 0) for u in all_usage),
            "token_scope": "includes evaluated requests and any recorded conversational primer requests",
            "semantic_task_success_rate": None,
            "note": "Task success needs per-case quality review; source recall and tool routing are proxies.",
        }
        self.report["budget_after"] = self.call("GET", "/api/budget")
        self.save()
        print(json.dumps(self.report["summary"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "holdout", "all"], default="dev")
    parser.add_argument("--ids", help="Comma-separated case IDs for a targeted regression")
    parser.add_argument("--report", default="evaluation.json")
    args = parser.parse_args()
    Evaluation(args.split, args.ids, args.report).run()

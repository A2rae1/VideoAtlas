"""Resume the failed real-video material task, preserving its completed map batches."""

import json
import time
from pathlib import Path

import httpx
from videoatlas.config import load


def main():
    private = Path(__file__).resolve().parents[1] / ".local/verification"
    original = json.loads((private / "optimization-r1-live.json").read_text(encoding="utf-8"))
    credentials = json.loads((private / "optimization-r1-account.json").read_text(encoding="utf-8"))
    job = next(j for j in original["jobs"] if j["kind"] == "ANALYZE")
    report = {"source_run": "optimization-r1-live.json", "job": job["id"], "started": time.time()}
    output = private / "optimization-r1-recovery.json"
    with httpx.Client(base_url=load().control_url, timeout=90) as client:
        token = client.post("/api/auth/login", json=credentials).raise_for_status().json()["token"]
        client.headers["Authorization"] = "Bearer " + token
        retried = client.post(f"/api/jobs/{job['id']}/retry").raise_for_status().json()
        report["retry_round"] = retried["retry_round"]
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        last = ""
        for _ in range(600):
            row = client.get(f"/api/jobs/{job['id']}").raise_for_status().json()
            if row["stage"] != last:
                print("NOTES", row["state"], row["stage"], flush=True)
                last = row["stage"]
            if row["state"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                report.update(
                    {k: row.get(k) for k in ["state", "error_code", "total_attempts", "retry_round"]}
                )
                if row["result"]:
                    result = json.loads(row["result"])
                    report["coverage"] = result.get("coverage")
                    report["artifact_result"] = result
                output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                if row["state"] != "SUCCEEDED":
                    raise AssertionError(str({k: report[k] for k in ["state", "error_code"]}))
                print("PASS complete notes after checkpointed retry", flush=True)
                return
            time.sleep(2)
        raise TimeoutError("Material retry did not finish")


if __name__ == "__main__":
    main()

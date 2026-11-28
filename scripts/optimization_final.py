"""Final native HTTP checks: cached full notes, audio preflight, atomic correction and retry quota."""

import argparse
import hashlib
import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import httpx
from videoatlas.config import load


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=["materials", "faults"], required=True)
    parser.add_argument("--expect-cached", action="store_true")
    parser.add_argument("--report", type=Path)
    options = parser.parse_args()
    phase = options.phase
    root = Path(__file__).resolve().parents[1]
    private = root / ".local/verification"
    original = json.loads((private / "optimization-r1-live.json").read_text(encoding="utf-8"))
    credentials = json.loads((private / "optimization-r1-account.json").read_text(encoding="utf-8"))
    result = {"phase": phase, "checks": [], "started": time.time()}
    target = options.report or private / f"optimization-r1-final-{phase}.json"

    def check(name, condition):
        result["checks"].append({"name": name, "passed": bool(condition)})
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if not condition:
            raise AssertionError(name)
        print("PASS", name, flush=True)

    with httpx.Client(base_url=load().control_url, timeout=90) as client:
        identity = client.post("/api/auth/login", json=credentials).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + identity["token"]

        def call(method, path, **kwargs):
            response = client.request(method, "/api" + path, **kwargs)
            response.raise_for_status()
            return response.json() if response.content else None

        def wait(job):
            for _ in range(600):
                row = call("GET", "/jobs/" + job["id"])
                if row["state"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                    return row
                time.sleep(1)
            raise TimeoutError("Final smoke job did not finish")

        if phase == "materials":
            start = time.monotonic()
            job = call(
                "POST",
                f"/courses/{original['course']}/analysis",
                headers={"Idempotency-Key": uuid.uuid4().hex},
                json={
                    "assetId": original["asset"],
                    "mode": "NOTES",
                    "goal": "整理视频中项目准备、八股与算法学习的方法，保留出处。",
                },
            )
            row = wait(job)
            result["job"] = row["id"]
            result["state"] = row["state"]
            result["error_code"] = row["error_code"]
            check("final full-source material published", row["state"] == "SUCCEEDED")
            material = json.loads(row["result"])
            result["elapsed_seconds"] = time.monotonic() - start
            result["material"] = material
            check("all 34 map batches retained", material["coverage"]["batches_completed"] == 34)
            usage = call("GET", f"/jobs/{row['id']}/usage")
            result["provider_calls"] = len(usage)
            if options.expect_cached:
                check("republication reuses checkpoints without provider calls", len(usage) == 0)
            check(
                "source-bound navigation and chapters present",
                bool(material["citations"]) and len(material["chapters"]) == 34,
            )
        else:
            fixture = root / ".local/optimization-r1/audio-only.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=2",
                    "-c:a",
                    "aac",
                    str(fixture),
                ],
                check=True,
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            data = fixture.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            upload = call(
                "POST",
                "/uploads",
                json={
                    "courseId": original["course"],
                    "name": "preflight-audio-only.mp4",
                    "kind": "VIDEO",
                    "size": len(data),
                    "parts": 1,
                    "sha256": digest,
                },
            )
            call(
                "PUT",
                f"/uploads/{upload['id']}/parts/0",
                content=data,
                headers={"X-Content-SHA256": digest, "Content-Type": "application/octet-stream"},
            )
            asset = call("POST", f"/uploads/{upload['id']}/complete")
            start = time.monotonic()
            failed = wait(
                call("POST", f"/assets/{asset['id']}/process", headers={"Idempotency-Key": uuid.uuid4().hex})
            )
            result["preflight_seconds"] = time.monotonic() - start
            check(
                "audio-only MP4 returns explicit preflight failure",
                failed["state"] == "FAILED" and failed["error_code"] == "NO_VIDEO_STREAM",
            )
            worker_script = root / "scripts/worker-control.ps1"

            def worker(action):
                subprocess.run(
                    [
                        shutil.which("pwsh") or shutil.which("powershell"),
                        "-NoProfile",
                        "-File",
                        str(worker_script),
                        "-Action",
                        action,
                    ],
                    check=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )

            active = []
            worker("stop")
            try:
                before = next(
                    a
                    for a in call("GET", f"/courses/{original['course']}/assets")
                    if a["id"] == original["asset"]
                )
                span = call("GET", f"/assets/{original['asset']}/spans")[0]
                for _ in range(8):
                    active.append(
                        call(
                            "POST",
                            f"/courses/{original['course']}/analysis",
                            headers={"Idempotency-Key": uuid.uuid4().hex},
                            json={
                                "assetId": original["asset"],
                                "mode": "NOTES",
                                "goal": "controlled quota probe; cancelled before worker restart",
                            },
                        )
                    )
                response = client.post(f"/api/jobs/{failed['id']}/retry")
                check("HTTP retry respects eight-active-job quota", response.status_code == 409)
                response = client.post(
                    f"/api/assets/{original['asset']}/corrections",
                    json={
                        "revision": before["revision"],
                        "spanId": span["span_id"],
                        "text": "controlled rollback probe",
                    },
                )
                after = next(
                    a
                    for a in call("GET", f"/courses/{original['course']}/assets")
                    if a["id"] == original["asset"]
                )
                check(
                    "HTTP full-queue correction leaves source ready and revision unchanged",
                    response.status_code == 409
                    and after["state"] == "READY"
                    and after["revision"] == before["revision"],
                )
            finally:
                for job in active:
                    call("POST", f"/jobs/{job['id']}/cancel")
                worker("start")
            retried = call("POST", f"/jobs/{failed['id']}/retry")
            final = wait(retried)
            check(
                "HTTP manual retry is executed as a new round",
                final["retry_round"] == 1
                and final["attempts"] == 1
                and final["total_attempts"] == 2
                and final["error_code"] == "NO_VIDEO_STREAM",
            )
        result["status"] = "passed"
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

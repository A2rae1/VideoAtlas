"""Real HTTP/MySQL settlement replay in an isolated test schema; no LLM request."""

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
from benchmark_asr_batch import stop_owned_process
from dotenv import dotenv_values
from videoatlas.config import Settings
from videoatlas.control import Control
from videoatlas.usage_receipts import UsageReceipts


def main():
    root = Path(__file__).resolve().parents[1]
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, default=root / ".local/verification/r18-usage-http.json")
    out = cli.parse_args().output
    if out.exists():
        raise ValueError("Preserve previous evidence")
    private = out.with_suffix(".work")
    private.mkdir(exist_ok=False)
    (private / "harness.py").write_bytes(Path(__file__).read_bytes())
    env = os.environ | {k: v for k, v in dotenv_values(root / ".env").items() if v is not None}
    url = "http://127.0.0.1:18096"
    original_url = env["ATLAS_DB_URL"]
    assert original_url.startswith("jdbc:mysql://127.0.0.1:13408/videoatlas?")
    env.update(
        ATLAS_PORT="18096",
        ATLAS_CONTROL_URL=url,
        ATLAS_DB_URL=original_url.replace("/videoatlas?", "/videoatlas_r18_test?"),
        ATLAS_DATA=str(private / "control"),
        ATLAS_QUEUE="local",
        ATLAS_STORAGE="local",
        ATLAS_REDIS_ENABLED="false",
        LIVE_MODEL_ENABLED="false",
    )
    jar = root / "control/target/videoatlas-control-0.1.0.jar"
    report = {
        "scope": __doc__,
        "provider_calls": 0,
        "schema": "videoatlas_r18_test",
        "control_jar_sha256": hashlib.sha256(jar.read_bytes()).hexdigest(),
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "worker_source_sha256": {
            name: hashlib.sha256((root / "worker/src/videoatlas" / name).read_bytes()).hexdigest()
            for name in ("worker.py", "llm.py", "usage_receipts.py", "files.py")
        },
    }
    with (private / "control.log").open("wb") as log:
        app = subprocess.Popen(
            ["java", "-Xms64m", "-Xmx256m", "-jar", str(jar)],
            cwd=root,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            with httpx.Client(base_url=url, timeout=15) as client:
                for _ in range(60):
                    if app.poll() is not None:
                        raise RuntimeError("Isolated control exited")
                    try:
                        if client.get("/actuator/health").is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.5)
                else:
                    raise TimeoutError("Isolated control health")

                def call(method, path, **kwargs):
                    response = client.request(method, path, **kwargs)
                    response.raise_for_status()
                    return response.json() if response.content else {}

                user = call(
                    "POST",
                    "/api/auth/register",
                    json={"email": uuid.uuid4().hex + "@r18.test", "password": secrets.token_urlsafe(24)},
                )
                client.headers["Authorization"] = "Bearer " + user["token"]
                course = call("POST", "/api/courses", json={"title": "r18 usage replay"})["id"]
                data = b"1\n00:00:00,000 --> 00:00:03,000\nSettlement fixture.\n"
                sha = hashlib.sha256(data).hexdigest()
                upload = call(
                    "POST",
                    "/api/uploads",
                    json=dict(
                        courseId=course, name="r18.srt", kind="SUBTITLE", size=len(data), parts=1, sha256=sha
                    ),
                )["id"]
                call(
                    "PUT",
                    f"/api/uploads/{upload}/parts/0",
                    content=data,
                    headers={"X-Content-SHA256": sha, "Content-Type": "application/octet-stream"},
                )
                asset = call("POST", f"/api/uploads/{upload}/complete")["id"]
                job = call(
                    "POST", f"/api/assets/{asset}/process", headers={"Idempotency-Key": uuid.uuid4().hex}
                )
                settings = Settings(
                    _env_file=None, control_url=url, internal_token=env["ATLAS_INTERNAL_TOKEN"]
                )
                control = Control(settings)
                try:
                    for _ in range(20):
                        claim = control.post("claim", {"worker": "r18-receipt", "kinds": ["INGEST"]})
                        if claim:
                            break
                        time.sleep(0.2)
                    assert claim["id"] == job["id"]
                    reserved = control.post(
                        "budget/reserve",
                        {
                            "job": job["id"],
                            "worker": "r18-receipt",
                            "generation": claim["generation"],
                            "model": "deepseek-flash",
                        },
                    )["call"]
                    store = UsageReceipts(private / "receipts")
                    body = dict(call=reserved, input=50, output=100, reasoning=70, latency=12)
                    store.record(body)
                    # Crash after the server committed and before deleting the
                    # local receipt. Restart must only replay settlement.
                    code = """import os,json,sys
import httpx
r=httpx.post(sys.argv[1]+'/internal/budget/settle',json=json.loads(sys.argv[2]),headers={'X-Atlas-Internal':os.environ['ATLAS_INTERNAL_TOKEN']},timeout=15)
r.raise_for_status()
os._exit(23)
"""
                    crashed = subprocess.run(
                        [sys.executable, "-c", code, url, json.dumps(body)],
                        env=env,
                        timeout=25,
                        check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    assert crashed.returncode == 23
                    first = call("GET", "/api/budget")
                    recovered = UsageReceipts(private / "receipts")
                    assert recovered.replay(control) == 1
                    second = call("GET", "/api/budget")
                    assert first == second
                    assert recovered.replay(control) == 0
                    usage = call("GET", f"/api/jobs/{job['id']}/usage")
                    assert len(usage) == 1 and usage[0]["state"] == "SETTLED"
                    with recovered.connect() as db:
                        assert db.execute("SELECT COUNT(*) FROM receipt").fetchone()[0] == 0
                    report.update(
                        job=job["id"],
                        call=reserved,
                        crash_exit=23,
                        replayed=1,
                        budget_before_replay=first,
                        budget_after_replay=second,
                        usage=usage,
                        initial_phase_passed=True,
                    )
                    # Exercise the actual worker's startup reconciliation too,
                    # including a known usage receipt after task cancellation.
                    second_call = control.post(
                        "budget/reserve",
                        {
                            "job": job["id"],
                            "worker": "r18-receipt",
                            "generation": claim["generation"],
                            "model": "deepseek-flash",
                            "profile": "standard",
                        },
                    )["call"]
                    worker_data = private / "worker"
                    UsageReceipts.for_control(worker_data, url).record(
                        {
                            "call": second_call,
                            "input": 10,
                            "output": 20,
                            "reasoning": 0,
                            "latency": 7,
                        }
                    )
                    call("POST", f"/api/jobs/{job['id']}/cancel")
                    worker_env = env | {"ATLAS_WORKER_DATA": str(worker_data), "LIVE_MODEL_ENABLED": "false"}
                    with (private / "worker.log").open("wb") as worker_log:
                        worker = subprocess.Popen(
                            [sys.executable, "-m", "videoatlas.worker"],
                            env=worker_env,
                            cwd=root,
                            stdout=worker_log,
                            stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                        try:
                            begin = time.monotonic()
                            for _ in range(60):
                                if worker.poll() is not None:
                                    raise RuntimeError("Reconciliation worker exited")
                                rows = call("GET", f"/api/jobs/{job['id']}/usage")
                                found = next((row for row in rows if row["id"] == second_call), None)
                                if found and found["state"] == "SETTLED":
                                    break
                                time.sleep(0.5)
                            else:
                                raise TimeoutError("Actual worker did not replay known receipt")
                            assert len(rows) == 2 and all(row["state"] == "SETTLED" for row in rows)
                            report["actual_worker_startup_replay"] = dict(
                                call=second_call,
                                elapsed=time.monotonic() - begin,
                                task_cancelled=True,
                                states=[row["state"] for row in rows],
                            )
                        finally:
                            if worker.poll() is None:
                                stop_owned_process(worker)
                            report["worker_stopped"] = worker.poll() is not None
                    report["passed"] = True
                finally:
                    control.client.close()
        finally:
            app.terminate()
            try:
                app.wait(timeout=20)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait(timeout=5)
            report["control_stopped"] = app.poll() is not None
            out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

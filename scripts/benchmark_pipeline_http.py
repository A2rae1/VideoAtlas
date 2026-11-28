"""Measure a complete native HTTP pipeline against real project middleware.

Operator prepares the isolated videoatlas_r21 schema, models junction and middleware.
No production account is used. Model calls require --live; the shared isolated
ledger inherits prior spending and has a separate round cap set by the operator.
"""

import argparse
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import httpx
from dotenv import dotenv_values
from videoatlas.files import atomic_json

ROOT = Path(__file__).resolve().parents[1]
URL = "http://127.0.0.1:18096"
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}


def read_traces(path):
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []


def trace_seconds(row):
    if "start_unix_nano" in row:
        return (row["end_unix_nano"] - row["start_unix_nano"]) / 1e9
    return (
        datetime.fromisoformat(row["end_time"]) - datetime.fromisoformat(row["start_time"])
    ).total_seconds()


def parse_sse(lines, started, events):
    """Record only delivered events, ignoring reset/empty tokens for TTFT."""
    block = {}
    for line in lines:
        if line.startswith("event:"):
            block["kind"] = line[6:].strip()
        elif line.startswith("data:"):
            block.setdefault("data", []).append(line[5:].strip())
        elif not line and block:
            body = json.loads("\n".join(block.get("data", ["{}"])))
            events.append(dict(seconds=time.perf_counter() - started, kind=block.get("kind"), body=body))
            block = {}


def main():
    from benchmark_asr_batch import stop_owned_process

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--streaming", choices=["true", "false"], required=True)
    cli.add_argument("--live", action="store_true")
    cli.add_argument(
        "--budget-floor-cny", type=Decimal, help="Conservative inherited total, including unknown charges"
    )
    cli.add_argument("--round-budget-cny", type=Decimal, default=Decimal("10"))
    cli.add_argument("--warm-repeat", action="store_true")
    cli.add_argument(
        "--cache-ablation", action="store_true", help="Preserve then bypass this run's parse/vector caches"
    )
    cli.add_argument(
        "--dataset", type=Path, help="Frozen reference dataset; NASA video plus subtitle control"
    )
    cli.add_argument("--question", default="只根据视频，项目应该怎样准备？请列出两个要点并引用依据。")
    args = cli.parse_args()
    if args.live and args.budget_floor_cny is None:
        raise ValueError("Live runs must explicitly inherit prior conservative spending")
    floor = args.budget_floor_cny or Decimal("0")
    if not all(v.is_finite() and 0 <= v <= 300 for v in (floor, args.round_budget_cny)):
        raise ValueError("Invalid bounded budget")
    cap = min(Decimal("300"), floor + args.round_budget_cny)
    out = args.output.resolve()
    work = out.with_suffix(".work")
    if (
        out.exists()
        or not (work / "worker/models").is_dir()
        or (work / "worker/media").exists()
        or (work / "worker/evidence.sqlite3").exists()
    ):
        raise ValueError("Preserve prior evidence; prepare the isolated models junction first")
    env = os.environ | {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    env.update(
        ATLAS_PORT="18096",
        ATLAS_CONTROL_URL=URL,
        ATLAS_WORKER="http://127.0.0.1:18097",
        ATLAS_DB_URL="jdbc:mysql://127.0.0.1:23408/videoatlas_r21?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC",
        ATLAS_DB_USER="videoatlas",
        ATLAS_DATA=str(work / "control"),
        ATLAS_WORKER_DATA=str(work / "worker"),
        ATLAS_QUEUE="rocketmq",
        ATLAS_STORAGE="s3",
        ATLAS_REDIS_ENABLED="true",
        LIVE_MODEL_ENABLED=str(args.live).lower(),
        OCR_STREAMING=args.streaming,
        PYTHONPATH=str(ROOT / "worker/src"),
        PYTHONUTF8="1",
        OMP_NUM_THREADS="2",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        HF_HUB_OFFLINE="1",
    )
    for port in (18096, 18097):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError("Do not replace an existing listener")
    jar = ROOT / "control/target/videoatlas-control-0.1.0.jar"
    source = args.source.resolve()
    source_bytes = source.read_bytes()
    report = dict(
        scope=__doc__,
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
        source_bytes=len(source_bytes),
        streaming=args.streaming == "true",
        live=args.live,
        jar_sha256=hashlib.sha256(jar.read_bytes()).hexdigest(),
        runs=[],
        settings={
            key: env.get(key)
            for key in (
                "ASR_DEVICE",
                "ASR_MODEL",
                "ASR_CPU_THREADS",
                "ASR_BEAM_SIZE",
                "OCR_DEVICE",
                "MEDIA_PARALLEL",
                "DEEPSEEK_MODEL",
                "DEEPSEEK_THINKING",
                "DEEPSEEK_REASONING_EFFORT",
            )
        },
        quality="Raw output equivalence and external references must be reviewed separately",
        worker_source_sha256={
            str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((ROOT / "worker/src/videoatlas").glob("*.py"))
        },
    )
    (work / "harness.py").write_bytes(Path(__file__).read_bytes())

    def save():
        atomic_json(out, report)

    owned = []
    logs = []
    client = httpx.Client(base_url=URL, timeout=40)

    def call(method, path, **kwargs):
        response = client.request(method, "/api" + path, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else {}

    def launch(command, name):
        log = (work / (name + ".log")).open("wb")
        logs.append(log)
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        owned.append(process)
        return process

    def ready(url, process):
        for _ in range(150):
            if process.poll() is not None:
                raise RuntimeError("Owned service exited; inspect private log")
            try:
                if httpx.get(url, timeout=2).is_success:
                    return
            except httpx.TransportError:
                pass
            time.sleep(0.5)
        raise TimeoutError("Owned service readiness")

    def measure(path, body=None):
        started = time.perf_counter()
        row = call("POST", path, json=body or {}, headers={"Idempotency-Key": uuid.uuid4().hex})
        measurement = dict(job=row["id"], kind=row["kind"], accepted_seconds=time.perf_counter() - started)
        events, failures = [], []

        def receive():
            try:
                with httpx.Client(timeout=httpx.Timeout(600, connect=10)) as stream_client:
                    with stream_client.stream(
                        "GET",
                        URL + f"/api/jobs/{row['id']}/events",
                        headers={"Authorization": client.headers["Authorization"]},
                    ) as response:
                        response.raise_for_status()
                        parse_sse(response.iter_lines(), started, events)
            except Exception as error:  # noqa: BLE001 - retain observer failures as evidence
                failures.append(type(error).__name__)

        observer = threading.Thread(target=receive, daemon=True)
        observer.start()
        deadline = started + 1200
        last_state = None
        while time.perf_counter() < deadline:
            current = call("GET", f"/jobs/{row['id']}")
            if current["state"] != last_state:
                print(row["kind"], current["state"], round(time.perf_counter() - started, 2), flush=True)
                measurement.setdefault("state_observations", []).append(
                    dict(state=current["state"], seconds=time.perf_counter() - started)
                )
                last_state = current["state"]
            if current["state"] in TERMINAL:
                break
            time.sleep(0.3)
        else:
            call("POST", f"/jobs/{row['id']}/cancel")
            raise TimeoutError("Measurement deadline; cancellation requested")
        measurement.update(
            state=current["state"],
            error_code=current.get("error_code"),
            terminal_observed_seconds=time.perf_counter() - started,
            created_unix_ms=current["created"],
            updated_unix_ms=current["updated"],
            result=json.loads(current["result"]) if current.get("result") else None,
        )
        observer.join(timeout=15)
        measurement["sse_events"] = events
        measurement["observer_errors"] = failures + (["ObserverStillRunning"] if observer.is_alive() else [])
        tokens = [e["seconds"] for e in events if e["kind"] == "token" and e["body"].get("text")]
        measurement["first_delivered_answer_text_seconds"] = tokens[0] if tokens else None
        measurement["usage"] = call("GET", f"/jobs/{row['id']}/usage")
        report["runs"].append(measurement)
        save()
        if current["state"] != "SUCCEEDED" or measurement["observer_errors"]:
            raise AssertionError("Task or event observer failed; preserve this run")
        return measurement

    try:
        save()
        control = launch(["java", "-Xms64m", "-Xmx384m", "-jar", str(jar)], "control")
        ready(URL + "/actuator/health", control)
        # Inherit all historical conservative spending. Do not reset between runs.
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "videoatlas-mysql-1",
                "sh",
                "-c",
                'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot videoatlas_r21',
            ],
            input=(
                f"UPDATE budget_account SET upper_cny=GREATEST(upper_cny,{floor}),cap_cny={cap} WHERE id=1;"
            ),
            text=True,
            check=True,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        worker = launch(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "videoatlas.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                "18097",
                "--log-level",
                "warning",
            ],
            "worker",
        )
        ready("http://127.0.0.1:18097/health", worker)
        account = dict(email=uuid.uuid4().hex + "@pipeline.test", password=secrets.token_urlsafe(24))
        identity = call("POST", "/auth/register", json=account)
        client.headers["Authorization"] = "Bearer " + identity["token"]
        report["budget_before"] = call("GET", "/budget")
        course = call("POST", "/courses", json={"title": "Fixed-device pipeline " + out.stem})["id"]
        report["course"] = course
        upload_started = time.perf_counter()
        size = 5 * 1024**2
        upload = call(
            "POST",
            "/uploads",
            json=dict(
                courseId=course,
                name=source.name,
                kind="VIDEO",
                size=len(source_bytes),
                parts=(len(source_bytes) + size - 1) // size,
                sha256=report["source_sha256"],
            ),
        )["id"]
        for number, offset in enumerate(range(0, len(source_bytes), size)):
            part = source_bytes[offset : offset + size]
            call(
                "PUT",
                f"/uploads/{upload}/parts/{number}",
                content=part,
                headers={
                    "X-Content-SHA256": hashlib.sha256(part).hexdigest(),
                    "Content-Type": "application/octet-stream",
                },
            )
        transfer_done = time.perf_counter()
        asset = call("POST", f"/uploads/{upload}/complete")["id"]
        report["upload"] = dict(
            api_create_and_parts_seconds=transfer_done - upload_started,
            merge_seconds=time.perf_counter() - transfer_done,
            total_seconds=time.perf_counter() - upload_started,
            scope="Loopback transfer via Java to real S3; not WAN throughput",
        )
        report["asset"] = asset
        measure(f"/assets/{asset}/process")
        if args.warm_repeat or args.cache_ablation:
            measure(f"/assets/{asset}/process")
        if args.cache_ablation:
            # This directory was created for this run and cannot contain user caches.
            # Preserve the original data; never move the shared models junction.
            private_root = (ROOT / ".local/verification").resolve()
            if not work.is_relative_to(private_root):
                raise ValueError("Cache ablation is limited to this project's private test directory")
            media = work / "worker/media"
            disabled = work / "worker/disabled-media-checkpoints"
            if disabled.exists():
                raise ValueError("Do not overwrite prior ablation evidence")
            media.rename(disabled)
            with sqlite3.connect(work / "worker/evidence.sqlite3", timeout=20) as db:
                with sqlite3.connect(work / "disabled-evidence.sqlite3") as backup:
                    db.backup(backup)
                removed = db.execute("SELECT COUNT(*) FROM embedding_cache").fetchone()[0]
                db.execute("DELETE FROM embedding_cache")
            report["cache_ablation"] = dict(
                bypassed_vector_rows=removed,
                scope="Same process and warmed model weights; preserve then bypass only test parse checkpoints and document-vector rows. OS/thermal state uncontrolled.",
            )
            measure(f"/assets/{asset}/process")
        # Verify actual user-facing READY and a post-publication search, not just worker return.
        assets = call("GET", f"/courses/{course}/assets")
        assert next(a for a in assets if a["id"] == asset)["state"] == "READY"
        report["published_spans"] = call("GET", f"/assets/{asset}/spans")
        if args.dataset:
            if not args.live:
                raise ValueError("Reference evaluation requires explicit --live")
            raw_dataset = args.dataset.read_bytes()
            dataset = json.loads(raw_dataset)
            if report["source_sha256"] != dataset["sources"]["nasa"]["input_file_sha256"]:
                raise ValueError("Reference dataset and video input differ")
            subtitle = source.parent / dataset["sources"]["contrast"]["input_file"]
            data = subtitle.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest != dataset["sources"]["contrast"]["input_file_sha256"]:
                raise ValueError("Reference subtitle identity changed")
            upload = call(
                "POST",
                "/uploads",
                json=dict(
                    courseId=course,
                    name=subtitle.name,
                    kind="SUBTITLE",
                    size=len(data),
                    parts=1,
                    sha256=digest,
                ),
            )["id"]
            call(
                "PUT",
                f"/uploads/{upload}/parts/0",
                content=data,
                headers={
                    "X-Content-SHA256": digest,
                    "Content-Type": "application/octet-stream",
                },
            )
            contrast = call("POST", f"/uploads/{upload}/complete")["id"]
            measure(f"/assets/{contrast}/process")
            report["reference_dataset_sha256"] = hashlib.sha256(raw_dataset).hexdigest()
            report["evaluation"] = []
            report["reference_spans"] = {
                "nasa": report["published_spans"],
                "contrast": call("GET", f"/assets/{contrast}/spans"),
            }
            report["evaluation_assets"] = dict(nasa=asset, contrast=contrast)
            for case in dataset["cases"]:
                target = {"nasa": asset, "contrast": contrast}.get(case["source"])
                chat = call("POST", f"/courses/{course}/conversations", json={"assetId": target})["id"]
                evaluation = dict(id=case["id"], human_review=None, ai_semantic_review=None)
                report["evaluation"].append(evaluation)
                retrieval = call(
                    "POST",
                    "/mcp",
                    headers={
                        "MCP-Protocol-Version": "2025-06-18",
                        "Accept": "application/json, text/event-stream",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": case["id"],
                        "method": "tools/call",
                        "params": {
                            "name": "search_course",
                            "arguments": {"courseId": course, "query": case["question"]},
                        },
                    },
                )["result"]
                if retrieval.get("isError"):
                    raise AssertionError("Real retrieval probe failed")
                evaluation["course_probe_at_6"] = json.loads(retrieval["content"][0]["text"])[:6]
                evaluation["probe_scope"] = (
                    "Course-wide MCP retrieval; separate from scoped Agent tool selection"
                )
                if case.get("primer"):
                    primer = measure(f"/conversations/{chat}/messages", {"question": case["primer"]})
                    evaluation["primer_job"] = primer["job"]
                result = measure(f"/conversations/{chat}/messages", {"question": case["question"]})
                evaluation["job"] = result["job"]
                evaluation["answer_type_match"] = result["result"].get("answer_type") == case["expected_type"]
                save()
                print("REFERENCE", case["id"], result["state"], flush=True)
        elif args.live:
            chat = call("POST", f"/courses/{course}/conversations", json={"assetId": asset})["id"]
            measure(f"/conversations/{chat}/messages", {"question": args.question})
        report["budget_after"] = call("GET", "/budget")
        report["status"] = "SUCCEEDED"
    except Exception as error:  # noqa: BLE001 - preserve failure without credentials/request headers
        report.update(status="FAILED", error_type=type(error).__name__)
        raise
    finally:
        for process in reversed(owned):
            stop_owned_process(process)
        for log in logs:
            log.close()
        report["owned_processes_stopped"] = all(p.poll() is not None for p in owned)
        report["worker_traces"] = read_traces(work / "worker/traces.jsonl")
        report["control_traces"] = read_traces(work / "control/traces.jsonl")
        for row in report["runs"]:
            traces = report["worker_traces"]
            roots = [
                t
                for t in traces
                if t.get("attributes", {}).get("job.id") == row["job"] and t["name"].startswith("worker.")
            ]
            if roots:
                root = roots[0]
                related = [
                    t for t in traces if t.get("context", {}).get("trace_id") == root["context"]["trace_id"]
                ]
                row["worker_spans_seconds"] = [
                    dict(name=t["name"], seconds=trace_seconds(t)) for t in related
                ]
                claimed = datetime.fromisoformat(root["start_time"]).timestamp()
                row["created_to_worker_start_seconds"] = claimed - row["created_unix_ms"] / 1000
        save()
        client.close()
        print(json.dumps({k: report.get(k) for k in ("status", "budget_after", "owned_processes_stopped")}))


if __name__ == "__main__":
    main()

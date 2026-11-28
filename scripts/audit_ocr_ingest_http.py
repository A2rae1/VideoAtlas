"""Actual Java HTTP leases + native INGEST + OCR + embedding, in an isolated H2/local-object fixture.

No model API, MySQL or MQ claim. Reuses local model files through an explicit
models junction prepared by the operator. All accounts/data stay in this run.
"""

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import time
import uuid
from pathlib import Path

import httpx
import onnxruntime
from benchmark_asr_batch import stop_owned_process
from dotenv import dotenv_values
from videoatlas.config import load
from videoatlas.worker import Worker


def main():
    root = Path(__file__).resolve().parents[1]
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, default=root / ".local/verification/r19-http-ingest.json")
    out = cli.parse_args().output.resolve()
    private = out.with_suffix(".work")
    if out.exists():
        raise ValueError("Preserve previous evidence")
    if not (private / "worker/models").is_dir():
        raise ValueError("Prepare a local models junction first; no repeat model download")
    (private / "harness.py").write_bytes(Path(__file__).read_bytes())
    env = os.environ | {k: v for k, v in dotenv_values(root / ".env").items() if v is not None}
    url = "http://127.0.0.1:18096"
    env.update(
        ATLAS_PORT="18096",
        ATLAS_CONTROL_URL=url,
        ATLAS_DB_URL="jdbc:h2:file:"
        + str(private / "database").replace("\\", "/")
        + ";MODE=MySQL;DATABASE_TO_LOWER=TRUE",
        ATLAS_DB_USER="sa",
        ATLAS_DB_PASSWORD="",
        ATLAS_DATA=str(private / "control"),
        ATLAS_QUEUE="local",
        ATLAS_STORAGE="local",
        ATLAS_LOCAL_OBJECT_ROOT=str(private / "objects"),
        ATLAS_REDIS_ENABLED="false",
        LIVE_MODEL_ENABLED="false",
    )
    source = private / "phrase.mp4"
    settings = load().model_copy(
        update=dict(
            control_url=url,
            data=private / "worker",
            storage="local",
            local_object_root=private / "control/objects",
            live_model_enabled=False,
            ocr_device="dml",
            ocr_streaming=True,
            ocr_dml_runtime=root / ".local/ocr-runtime",
            qdrant_url="http://127.0.0.1:16335",
        )
    )
    subprocess.run(
        [
            settings.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-loop",
            "1",
            "-i",
            str(root / ".local/verification/r17-frame-gate-final/0.png"),
            "-t",
            "2",
            "-an",
            "-pix_fmt",
            "yuv420p",
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    jar = root / "control/target/videoatlas-control-0.1.0.jar"
    report = dict(
        scope=__doc__,
        checks=[],
        jobs=[],
        provider_calls=0,
        control_jar_sha256=hashlib.sha256(jar.read_bytes()).hexdigest(),
    )

    def check(name, passed):
        report["checks"].append(dict(name=name, passed=bool(passed)))
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        assert passed, name

    worker = None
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
            with httpx.Client(base_url=url, timeout=25) as client:
                for _ in range(90):
                    if app.poll() is not None:
                        raise RuntimeError("Isolated Java exited")
                    try:
                        if client.get("/actuator/health").is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.5)
                else:
                    raise TimeoutError("Isolated Java readiness")

                def call(method, path, **kwargs):
                    r = client.request(method, path, **kwargs)
                    r.raise_for_status()
                    return r.json() if r.content else {}

                user = call(
                    "POST",
                    "/api/auth/register",
                    json=dict(email=uuid.uuid4().hex + "@ocr.test", password=secrets.token_urlsafe(24)),
                )
                client.headers["Authorization"] = "Bearer " + user["token"]
                course = call("POST", "/api/courses", json=dict(title="R19 isolated OCR ingest"))["id"]
                data = source.read_bytes()
                sha = hashlib.sha256(data).hexdigest()
                upload = call(
                    "POST",
                    "/api/uploads",
                    json=dict(
                        courseId=course, name="phrase.mp4", kind="VIDEO", size=len(data), parts=1, sha256=sha
                    ),
                )["id"]
                call(
                    "PUT",
                    f"/api/uploads/{upload}/parts/0",
                    content=data,
                    headers={"X-Content-SHA256": sha, "Content-Type": "application/octet-stream"},
                )
                asset = call("POST", f"/api/uploads/{upload}/complete")["id"]
                worker = Worker(settings)
                for iteration in range(2):
                    submitted = call(
                        "POST", f"/api/assets/{asset}/process", headers={"Idempotency-Key": uuid.uuid4().hex}
                    )
                    for _ in range(40):
                        job = worker.control.post("claim", dict(worker=worker.identity, kinds=["INGEST"]))
                        if job:
                            break
                        time.sleep(0.25)
                    check("claimed exact isolated INGEST " + str(iteration), job["id"] == submitted["id"])
                    started = time.perf_counter()
                    worker.execute(job)
                    row = call("GET", "/api/jobs/" + job["id"])
                    check("real task committed " + str(iteration), row["state"] == "SUCCEEDED")
                    result = json.loads(row["result"])
                    report["jobs"].append(dict(seconds=time.perf_counter() - started, result=result))
                    check(
                        "known phrase persisted " + str(iteration),
                        any("允许取消" in s["text"] for s in result["spans"]),
                    )
                    check("OCR child released " + str(iteration), worker.parser._ocr_client is None)
                    if iteration == 0:

                        def no_ocr(*a):
                            raise AssertionError("Complete parse cache must avoid OCR")

                        worker.parser.ocr = no_ocr
                check(
                    "identical cached raw spans",
                    report["jobs"][0]["result"]["spans"] == report["jobs"][1]["result"]["spans"],
                )
                sources = json.loads(job["payload"])["sources"]
                sources[0]["index_key"] = job["index_key"]
                payload = json.loads(job["payload"])
                hits = worker.repo.search(payload["owner"], course, sources, "取消规则")
                check(
                    "actual embedding retrieval contains phrase",
                    any("允许取消" in hit["text"] for hit in hits),
                )
                check(
                    "parent ORT remains CPU 1.31.1",
                    onnxruntime.__version__ == "1.31.1"
                    and "DmlExecutionProvider" not in onnxruntime.get_available_providers(),
                )
                report["ocr_metadata"] = worker.parser.ocr_metadata
                out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        finally:
            if worker:
                worker.parser.close_ocr()
                worker.repo.close()
                worker.control.client.close()
            stop_owned_process(app)
            report["owned_java_stopped"] = app.poll() is not None
            out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")


if __name__ == "__main__":
    main()

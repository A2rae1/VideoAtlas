"""Bounded diagnostic: original frame vs original plus deterministic left/right tiles.

Every tile records parent SHA and coordinates. Not published as product evidence.
Use a fixed plan with positive and negative cases; expected facts never enter prompts.
Requires ControlOnly startup so no application worker can claim diagnostic jobs.
"""

import argparse
import hashlib
import io
import json
import socket
import time
import uuid
from pathlib import Path

import httpx
from PIL import Image
from videoatlas.config import load
from videoatlas.control import Control, Lease
from videoatlas.files import atomic_json
from videoatlas.llm import Model


def digest(content):
    return hashlib.sha256(content).hexdigest()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("plan", type=Path)
    cli.add_argument("report", type=Path)
    args = cli.parse_args()
    root = Path(__file__).resolve().parents[2]
    private = root / "VideoAtlas/.local"
    registry = json.loads((private / "processes.json").read_text(encoding="utf-8-sig"))
    if any(row["role"] == "worker" for row in registry) or args.report.exists():
        raise ValueError("Need ControlOnly startup and a fresh evidence path")
    plan_bytes = args.plan.read_bytes()
    plan = json.loads(plan_bytes.decode("utf-8-sig"))
    settings, worker = load(), "visual-tiles-" + uuid.uuid4().hex
    from urllib.parse import urlparse

    endpoint = urlparse(settings.worker_url)
    with socket.socket() as listener:
        listener.bind((endpoint.hostname or "127.0.0.1", endpoint.port or 8097))
    control = Control(settings)
    report = {
        "scope": __doc__,
        "plan_sha256": digest(plan_bytes),
        "harness_sha256": digest(Path(__file__).read_bytes()),
        "model_requested": settings.deepseek_model,
        "results": [],
    }
    with httpx.Client(base_url=settings.control_url + "/api/", timeout=40) as client:

        def call(method, endpoint, **kwargs):
            return client.request(method, endpoint, **kwargs).raise_for_status().json()

        credentials = json.loads((private / "verification/optimization-r1-account.json").read_text("utf-8"))
        client.headers["Authorization"] = "Bearer " + call("POST", "auth/login", json=credentials)["token"]
        report["budget_before"] = call("GET", "budget")
        for i, case in enumerate(plan["cases"]):
            corpus = json.loads((root / case["corpus"]).read_text(encoding="utf-8"))
            original = (root / case["frame"]).read_bytes()
            if digest(original) != case["frame_sha256"]:
                raise ValueError("Fixed-plan frame changed")
            tiles, metadata = [], []
            with Image.open(io.BytesIO(original)) as image:
                w, h = image.size
                for box in [(0, 0, w // 2, h), (w // 2, 0, w, h)]:
                    buf = io.BytesIO()
                    image.crop(box).convert("RGB").save(buf, "JPEG", quality=90)
                    pixels = buf.getvalue()
                    tiles.append(pixels)
                    metadata.append(
                        {
                            "parent_sha256": digest(original),
                            "xyxy": box,
                            "tile_sha256": digest(pixels),
                            "byte_size": len(pixels),
                        }
                    )
            chat = call(
                "POST",
                f"courses/{corpus['course']}/conversations",
                json={"title": "有界局部观察对照 " + case["id"], "assetId": corpus["assets"][case["source"]]},
            )
            created = call(
                "POST",
                f"conversations/{chat['id']}/messages",
                json={"question": "诊断实验：" + case["question"]},
                headers={"Idempotency-Key": "tiles-" + chat["id"]},
            )
            deadline = time.monotonic() + 40
            while created["state"] == "QUEUED" and time.monotonic() < deadline:
                time.sleep(0.5)
                created = call("GET", f"jobs/{created['id']}")
            if created["state"] != "READY":
                raise RuntimeError("Diagnostic did not reach READY")
            job = control.post("claim", {"worker": worker, "kinds": ["ASK"]})
            if not job or job["id"] != created["id"]:
                raise RuntimeError("Another task claimed; not executed; let its lease expire")
            source = json.loads(job["payload"])["sources"][0]
            if (
                source["id"] != corpus["assets"][case["source"]]
                or source["content_hash"] != corpus["source_hashes"][case["source"]]
            ):
                raise ValueError("Source scope changed")
            result = {
                "id": case["id"],
                "job_id": job["id"],
                "frame_sha256": digest(original),
                "source": {k: source[k] for k in ("id", "revision", "content_hash")},
                "time_ms": case["time_ms"],
                "tiles": metadata,
                "methods": {},
            }
            report["results"].append(result)
            with Lease(control, job, worker) as lease:
                try:
                    model = Model(settings, lease)
                    methods = ["original", "tiles"] if i % 2 == 0 else ["tiles", "original"]
                    result["order"] = methods
                    for method in methods:
                        images = [original] if method == "original" else [original, *tiles]
                        prompt = case["question"]
                        if method == "tiles":
                            prompt += "\n第1张是原始完整帧，第2/3张只是同一帧的左/右半幅细节，不是其他时刻。仅依据可见内容；没有目标就明确不能确认。"
                        begin = time.perf_counter()
                        response = model.vision(prompt, images)
                        result["methods"][method] = {
                            "prompt_sha256": digest(prompt.encode()),
                            "response": response,
                            "seconds": round(time.perf_counter() - begin, 3),
                        }
                        atomic_json(args.report, report)
                    control.post(
                        f"jobs/{job['id']}/complete",
                        lease.credentials()
                        | {
                            "result": {
                                "title": "局部观察诊断",
                                "answer_type": "insufficient",
                                "answer": "仅记录方法对照，未发布为产品视觉证据。",
                                "supplementary": "",
                                "citations": [],
                                "questions": [],
                            }
                        },
                    )
                    result["usage"] = call("GET", f"jobs/{job['id']}/usage")
                except Exception:
                    control.post(
                        f"jobs/{job['id']}/fail", lease.credentials() | {"code": "TILE_DIAGNOSTIC_FAILED"}
                    )
                    raise
                finally:
                    report["budget_after"] = call("GET", "budget")
                    atomic_json(args.report, report)
            print(case["id"], "paired diagnostic complete", flush=True)


if __name__ == "__main__":
    main()

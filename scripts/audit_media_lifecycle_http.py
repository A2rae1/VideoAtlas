"""Retry an explicitly selected malformed test job through real control/S3/FFprobe.

ControlOnly startup is required. Model entry is trapped; unrelated claimed jobs
are never executed. Original object storage and compact checkpoints are retained.
"""

import argparse
import hashlib
import json
import socket
import time
from pathlib import Path
from unittest.mock import patch

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json
from videoatlas.media import fingerprint
from videoatlas.worker import Worker


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("job")
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    root = Path(__file__).resolve().parents[2]
    private = root / "VideoAtlas/.local"
    registry = json.loads((private / "processes.json").read_text(encoding="utf-8-sig"))
    if args.output.exists() or any(row["role"] == "worker" for row in registry):
        raise ValueError("Need a fresh output and ControlOnly startup")
    settings = load()
    from urllib.parse import urlparse

    endpoint = urlparse(settings.worker_url)
    with socket.socket() as listener:
        listener.bind((endpoint.hostname or "127.0.0.1", endpoint.port or 8097))
    with httpx.Client(base_url=settings.control_url + "/api/", timeout=40) as client:

        def call(method, endpoint, **kwargs):
            return client.request(method, endpoint, **kwargs).raise_for_status().json()

        creds = json.loads((private / "verification/optimization-r1-account.json").read_text("utf-8"))
        client.headers["Authorization"] = "Bearer " + call("POST", "auth/login", json=creds)["token"]
        original = call("GET", f"jobs/{args.job}")
        if original["kind"] != "INGEST" or original["state"] != "FAILED":
            raise ValueError("Select an already failed disposable INGEST fixture")
        worker = Worker(settings)
        report = {
            "scope": __doc__,
            "job_id": args.job,
            "before": original,
            "budget_before": call("GET", "budget"),
        }
        call("POST", f"jobs/{args.job}/retry")
        started = time.perf_counter()
        deadline = time.monotonic() + 40
        while call("GET", f"jobs/{args.job}")["state"] == "QUEUED":
            if time.monotonic() > deadline:
                raise TimeoutError("Fixture not dispatched")
            time.sleep(0.3)
        job = worker.control.post("claim", {"worker": worker.identity, "kinds": ["INGEST"]})
        if not job or job["id"] != args.job:
            raise RuntimeError("Another task claimed; not executed; let lease expire")
        payload = json.loads(job["payload"])
        source = payload["sources"][0]
        key = hashlib.sha256(
            (payload["owner"] + source["kind"] + source["content_hash"] + fingerprint(settings)).encode()
        ).hexdigest()
        directory = settings.data / "media" / key
        report["cache_before_bytes"] = sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())
        with patch("videoatlas.worker.Model", side_effect=AssertionError("Unexpected paid model entry")):
            worker.execute(job)
        final = call("GET", f"jobs/{args.job}")
        report.update(
            after=final,
            elapsed_seconds=round(time.perf_counter() - started, 3),
            budget_after=call("GET", "budget"),
            cache_after_bytes=sum(p.stat().st_size for p in directory.rglob("*") if p.is_file()),
            remaining_files=[p.name for p in directory.rglob("*") if p.is_file()],
            model_calls=len(call("GET", f"jobs/{args.job}/usage")),
        )
        atomic_json(args.output, report)
        assert final["state"] == "FAILED" and final["error_code"] == "INVALID_VIDEO", final
        assert not (directory / "source.bin").exists()
        assert report["budget_before"] == report["budget_after"]
        assert report["model_calls"] == 0
        print("Real invalid-media rejection and cache cleanup passed")


if __name__ == "__main__":
    main()

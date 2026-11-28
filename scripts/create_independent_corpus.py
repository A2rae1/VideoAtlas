"""Ingest the two attributed W3C originals through the real upload/processing API."""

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
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    private = root / ".local/verification"
    raw = args.dataset.read_bytes()
    dataset = json.loads(raw.decode("utf-8-sig"))
    credentials = json.loads((private / "optimization-r1-account.json").read_text(encoding="utf-8"))
    state = (
        json.loads(args.manifest.read_text(encoding="utf-8"))
        if args.manifest.exists()
        else {
            "dataset_sha256": hashlib.sha256(raw).hexdigest(),
            "source_hashes": dataset["source_hashes"],
            "assets": {},
            "uploads": {},
            "jobs": {},
            "ingestion": {},
        }
    )
    if state["dataset_sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError("The questions must remain fixed throughout this baseline")
    with httpx.Client(base_url=load().control_url + "/api/", timeout=90) as client:

        def call(method, path, **kwargs):
            response = client.request(method, path, **kwargs).raise_for_status()
            return response.json() if response.content else None

        identity = call("POST", "auth/login", json=credentials)
        client.headers["Authorization"] = "Bearer " + identity["token"]
        if "course" not in state:
            state["budget_before_ingest"] = call("GET", "budget")
            state["course"] = call("POST", "courses", json={"title": "W3C独立来源质量验收"})["id"]
            atomic_json(args.manifest, state)
        inputs = dataset.get(
            "source_files",
            {
                "captions": "independent-w3c/video-captions.mp4",
                "keyboard": "independent-w3c/keyboard-compatibility.mp4",
            },
        )
        for name, filename in inputs.items():
            source_file = (private / filename).resolve()
            if not source_file.is_relative_to(private.resolve()):
                raise ValueError(
                    "Evaluation input must stay within this project's private verification directory"
                )
            content = source_file.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            if digest != dataset["source_hashes"][name]:
                raise ValueError("Source file differs from the pre-annotated original")
            if name not in state["uploads"]:
                state["uploads"][name] = call(
                    "POST",
                    "uploads",
                    json={
                        "courseId": state["course"],
                        "name": source_file.name,
                        "kind": "VIDEO",
                        "size": len(content),
                        "parts": (len(content) + 5 * 1024**2 - 1) // (5 * 1024**2),
                        "sha256": digest,
                    },
                )["id"]
                atomic_json(args.manifest, state)
            upload = state["uploads"][name]
            if name not in state["assets"]:
                present = {
                    part["part_no"]: part["digest"] for part in call("GET", f"uploads/{upload}")["parts"]
                }
                for index, start in enumerate(range(0, len(content), 5 * 1024**2)):
                    part = content[start : start + 5 * 1024**2]
                    part_hash = hashlib.sha256(part).hexdigest()
                    if index in present:
                        if present[index] != part_hash:
                            raise ValueError("An existing upload part has a different checksum")
                        continue
                    call(
                        "PUT",
                        f"uploads/{upload}/parts/{index}",
                        content=part,
                        headers={"X-Content-SHA256": part_hash, "Content-Type": "application/octet-stream"},
                    )
                asset = call("POST", f"uploads/{upload}/complete")
                assert call("POST", f"uploads/{upload}/complete")["id"] == asset["id"]
                state["assets"][name] = asset["id"]
                atomic_json(args.manifest, state)
            asset = state["assets"][name]
            started = time.monotonic()
            if name not in state["jobs"]:
                state["jobs"][name] = call(
                    "POST",
                    f"assets/{asset}/process",
                    headers={"Idempotency-Key": "independent-source-" + asset},
                )["id"]
                atomic_json(args.manifest, state)
            while True:
                job = call("GET", f"jobs/{state['jobs'][name]}")
                if job["state"] in {"FAILED", "CANCELLED"}:
                    raise RuntimeError(f"Source ingestion failed: {name} {job['error_code']}")
                if job["state"] == "SUCCEEDED":
                    break
                if time.monotonic() - started > 240:
                    call("POST", f"jobs/{job['id']}/cancel")
                    raise TimeoutError("Independent sample ingestion exceeded four minutes")
                time.sleep(1)
            result = json.loads(job["result"])
            spans = call("GET", f"assets/{asset}/spans")
            assert spans
            state["ingestion"][name] = {
                "elapsed_seconds": time.monotonic() - started,
                "span_count": len(spans),
                "sources": sorted({span["source"] for span in spans}),
                "retrieval_backend": result.get("retrieval_backend"),
            }
            atomic_json(args.manifest, state)
            print(name, job["state"], state["ingestion"][name], flush=True)
        state["budget_after_ingest"] = call("GET", "budget")
        assert state["budget_after_ingest"] == state["budget_before_ingest"], (
            "Local ingest should make no paid model calls"
        )
        atomic_json(args.manifest, state)


if __name__ == "__main__":
    main()

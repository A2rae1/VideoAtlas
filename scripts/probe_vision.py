"""Bounded, manually selected frame probe; not production visual citation support.

Uses newly leased private ASK jobs solely for the existing authoritative cost ledger.
The public job result explicitly states this is a diagnostic with no published evidence.
"""

import argparse
import hashlib
import json
import re
import time
import uuid
from pathlib import Path

import httpx
from videoatlas.config import load
from videoatlas.control import Control, Lease
from videoatlas.files import atomic_json
from videoatlas.llm import Model
from videoatlas.media import media_input, run_process


def automatic_times(settings, source, directory):
    """Question-independent scene cuts plus a 30s ceiling; at most twelve candidates."""
    directory.mkdir(exist_ok=True)
    output = run_process(
        [
            settings.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "info",
            "-y",
            *media_input(source),
            "-vf",
            "select='eq(n,0)+gt(scene,0.3)+gte(t-prev_selected_t,30)',showinfo,scale=640:640:force_original_aspect_ratio=decrease",
            "-fps_mode",
            "vfr",
            "-frames:v",
            "80",
            str(directory / "scene-%04d.jpg"),
        ],
        lambda: None,
        timeout=60,
    )
    times = [float(value) for value in re.findall(r"showinfo[^\n]*pts_time:\s*([\d.]+)", output)]
    times = times[: len(list(directory.glob("scene-*.jpg")))]
    if len(times) > 12:
        times = [times[round(i * (len(times) - 1) / 11)] for i in range(12)]
    if not times:
        raise ValueError("No automatic visual candidates")
    return times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--ids", nargs="+")
    parser.add_argument(
        "--single-first", action="store_true", help="Ablate multi-image fusion without changing the question"
    )
    parser.add_argument(
        "--auto-scenes",
        action="store_true",
        help="Question-independent scene/interval candidates, at most 12 frames and 3 calls per question",
    )
    parser.add_argument(
        "--reviewed-frames",
        action="store_true",
        help="Use manually reviewed diagnostic timestamps; never report as automatic retrieval",
    )
    args = parser.parse_args()
    settings = load()
    root = Path(__file__).resolve().parents[1]
    private = root / ".local/verification"
    manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    raw = args.dataset.read_bytes()
    dataset = json.loads(raw.decode("utf-8-sig"))
    if dataset["source_hashes"] != manifest["source_hashes"]:
        raise ValueError("Source hash mismatch")
    # Chosen from the publisher's description to isolate recognition, NOT automatic retrieval.
    samples = {"C09": [14, 15], "C10": [28, 32], "K09": [10, 12], "K10": [18, 20]}
    if args.reviewed_frames:
        samples = {"C09": [20, 22], "C10": [34, 36], "K09": [16, 17], "K10": [20, 21]}
    if args.report.exists():
        raise ValueError("Preserve existing probe evidence; choose a new report filename")
    if args.single_first:
        samples = {key: values[:1] for key, values in samples.items()}
    filenames = {"captions": "video-captions.mp4", "keyboard": "keyboard-compatibility.mp4"}
    control, worker = Control(settings), "vision-probe-" + uuid.uuid4().hex
    credentials = json.loads((private / "optimization-r1-account.json").read_text(encoding="utf-8"))
    report = {
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "source_hashes": dataset["source_hashes"],
        "selection": "automatic scene/30s interval, temporal cap12; diagnostic only"
        if args.auto_scenes
        else "manual diagnostic; no automatic frame retrieval claim",
        "model": settings.deepseek_model,
        "results": [],
    }
    frames_root = private / "vision-probe-frames"
    frames_root.mkdir(exist_ok=True)
    with httpx.Client(base_url=settings.control_url + "/api/", timeout=40) as client:

        def call(method, endpoint, **kwargs):
            return client.request(method, endpoint, **kwargs).raise_for_status().json()

        identity = call("POST", "auth/login", json=credentials)
        client.headers["Authorization"] = "Bearer " + identity["token"]
        report["budget_before"] = call("GET", "budget")
        atomic_json(args.report, report)
        for case in dataset["cases"]:
            if case["id"] not in samples or (args.ids and case["id"] not in args.ids):
                continue
            path = private / "independent-w3c" / filenames[case["source"]]
            if hashlib.sha256(path.read_bytes()).hexdigest() != dataset["source_hashes"][case["source"]]:
                raise ValueError("Local video hash mismatch")
            frames, metadata = [], []
            seconds = (
                automatic_times(settings, path, frames_root / (case["id"] + "-auto"))
                if args.auto_scenes
                else samples[case["id"]]
            )
            for second in seconds:
                target = frames_root / f"{case['id']}-{second}.jpg"
                run_process(
                    [
                        settings.ffmpeg,
                        "-v",
                        "error",
                        "-y",
                        "-ss",
                        str(second),
                        *media_input(path),
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale='min(1280,iw)':-2",
                        "-q:v",
                        "3",
                        str(target),
                    ],
                    lambda: None,
                    timeout=30,
                )
                frame = target.read_bytes()
                frames.append(frame)
                metadata.append(
                    {
                        "time_ms": second * 1000,
                        "path": str(target.relative_to(root)),
                        "sha256": hashlib.sha256(frame).hexdigest(),
                        "bytes": len(frame),
                    }
                )
            chat = call(
                "POST",
                f"courses/{manifest['course']}/conversations",
                json={"title": "视觉诊断 " + case["id"], "assetId": manifest["assets"][case["source"]]},
            )
            created = call(
                "POST",
                f"conversations/{chat['id']}/messages",
                json={"question": "诊断实验（不发布视觉证据）：" + case["question"]},
                headers={"Idempotency-Key": "vision-probe-" + chat["id"]},
            )
            deadline = time.monotonic() + 40
            while created["state"] == "QUEUED" and time.monotonic() < deadline:
                time.sleep(0.5)
                created = call("GET", f"jobs/{created['id']}")
            if created["state"] != "READY":
                raise RuntimeError("Probe task did not reach the ready queue")
            job = control.post("claim", {"worker": worker, "kinds": ["ASK"]})
            if not job or job["id"] != created["id"]:
                # Do not execute, fail or complete a different user's task. An
                # unexpected claim expires through the normal lease mechanism.
                raise RuntimeError("Stop other workers and ensure no ready ASK jobs before this probe")
            started = time.monotonic()
            with Lease(control, job, worker) as lease:
                try:
                    model = Model(settings, lease)
                    responses = []
                    for offset in range(0, len(frames), 4):
                        response = model.vision(case["question"], frames[offset : offset + 4])
                        responses.append({"frame_offset": offset, "response": response})
                    outcome = {
                        "id": case["id"],
                        "job_id": job["id"],
                        "frames": metadata,
                        "elapsed_seconds": round(time.monotonic() - started, 3),
                        "raw_response": response if len(responses) == 1 else None,
                        "raw_responses": responses,
                    }
                    report["results"].append(outcome)
                    atomic_json(args.report, report)
                    control.post(
                        f"jobs/{job['id']}/complete",
                        lease.credentials()
                        | {
                            "result": {
                                "title": "视觉诊断记录",
                                "answer_type": "insufficient",
                                "answer": "本任务仅测试手工选帧的视觉识别能力；结果保存在诊断报告中，尚未形成产品可引用的视觉证据，不能作为正式问答。",
                                "supplementary": "",
                                "citations": [],
                                "questions": [],
                            }
                        },
                    )
                    outcome["usage"] = call("GET", f"jobs/{job['id']}/usage")
                except Exception:
                    control.post(
                        f"jobs/{job['id']}/fail", lease.credentials() | {"code": "VISION_PROBE_FAILED"}
                    )
                    report["budget_after"] = call("GET", "budget")
                    atomic_json(args.report, report)
                    raise
            print(case["id"], "probe recorded", flush=True)
            report["budget_after"] = call("GET", "budget")
            atomic_json(args.report, report)


if __name__ == "__main__":
    main()

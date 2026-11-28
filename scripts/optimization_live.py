"""Round-one real video upload/preview/ingestion and bounded paid-model verification."""

import hashlib
import json
import secrets
import time
import uuid
from pathlib import Path

import httpx
from videoatlas.config import load

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / ".local/verification"


def main():
    video = Path("C:/Users/HM/Desktop/基于混子导向的技术岗速成实习路线，纯焚决.mp4")
    report = {
        "started": time.time(),
        "source": "user-selected real 29-minute audio/video file",
        "checks": [],
        "timings": {},
        "jobs": [],
    }
    output = PRIVATE / "optimization-r1-live.json"
    client = httpx.Client(base_url=load().control_url, timeout=90)

    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    def call(method, path, **kwargs):
        response = client.request(method, "/api" + path, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else None

    def check(name, ok):
        report["checks"].append({"name": name, "passed": bool(ok)})
        save()
        if not ok:
            raise AssertionError(name)
        print("PASS", name, flush=True)

    def wait(job, seconds=2400, asset=None):
        start = time.monotonic()
        deadline = start + seconds
        last = -1
        while time.monotonic() < deadline:
            row = call("GET", "/jobs/" + job["id"])
            if asset:
                preview = call("GET", "/assets/" + asset + "/preview")
                if preview["spans"] and "first_preview_seconds" not in report["timings"]:
                    report["timings"]["first_preview_seconds"] = time.monotonic() - start
                    report["timings"]["first_preview_complete"] = preview["complete"]
                    print(
                        "PREVIEW", round(report["timings"]["first_preview_seconds"], 2), "seconds", flush=True
                    )
                    save()
            current = int(row["progress"] // 5)
            if current != last:
                print("JOB", row["kind"], row["state"], row["progress"], row["stage"], flush=True)
                last = current
            if row["state"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                report["jobs"].append(
                    {
                        k: row.get(k)
                        for k in [
                            "id",
                            "kind",
                            "state",
                            "error_code",
                            "attempts",
                            "total_attempts",
                            "retry_round",
                        ]
                    }
                )
                save()
                if row["state"] != "SUCCEEDED":
                    raise AssertionError(str(report["jobs"][-1]))
                return row, time.monotonic() - start
            time.sleep(2)
        raise TimeoutError("Real video task did not reach a terminal state")

    try:
        credentials = {
            "email": "optimization-" + uuid.uuid4().hex + "@example.test",
            "password": secrets.token_urlsafe(24),
        }
        identity = call("POST", "/auth/register", json=credentials)
        client.headers["Authorization"] = "Bearer " + identity["token"]
        (PRIVATE / "optimization-r1-account.json").write_text(json.dumps(credentials), encoding="utf-8")
        course = call("POST", "/courses", json={"title": "真实视频优化验证"})
        report["course"] = course["id"]
        digest = hashlib.sha256()
        with video.open("rb") as stream:
            for block in iter(lambda: stream.read(5 * 1024 * 1024), b""):
                digest.update(block)
        report["source_sha256"] = digest.hexdigest()
        size = video.stat().st_size
        part_size = 5 * 1024 * 1024
        upload_start = time.monotonic()
        upload = call(
            "POST",
            "/uploads",
            json={
                "courseId": course["id"],
                "name": video.name,
                "kind": "VIDEO",
                "size": size,
                "parts": (size + part_size - 1) // part_size,
                "sha256": digest.hexdigest(),
            },
        )
        with video.open("rb") as stream:
            for i, block in enumerate(iter(lambda: stream.read(part_size), b"")):
                call(
                    "PUT",
                    f"/uploads/{upload['id']}/parts/{i}",
                    content=block,
                    headers={
                        "X-Content-SHA256": hashlib.sha256(block).hexdigest(),
                        "Content-Type": "application/octet-stream",
                    },
                )
        asset = call("POST", f"/uploads/{upload['id']}/complete")
        report["asset"] = asset["id"]
        report["timings"]["upload_seconds"] = time.monotonic() - upload_start
        check("real S3 multipart upload completed", asset["state"] == "UPLOADED")
        start = time.monotonic()
        job = call(
            "POST",
            f"/assets/{asset['id']}/process",
            headers={"Idempotency-Key": "real-video-" + uuid.uuid4().hex},
        )
        report["timings"]["admission_seconds"] = time.monotonic() - start
        row, elapsed = wait(job, asset=asset["id"])
        report["timings"]["ingest_seconds"] = elapsed
        result = json.loads(row["result"])
        check(
            "real ASR OCR Qdrant publication",
            bool(result["spans"]) and "qdrant" in result["retrieval_backend"],
        )
        report["spans"] = {
            "total": len(result["spans"]),
            "asr": sum(s["source"] == "ASR" for s in result["spans"]),
            "ocr": sum(s["source"] == "OCR" for s in result["spans"]),
        }
        check(
            "preview available before full index publication",
            not report["timings"]["first_preview_complete"]
            and report["timings"]["first_preview_seconds"] < elapsed,
        )
        # Reprocessing exercises the real raw/evidence vector cache, not a manually seeded shortcut.
        cached = call(
            "POST",
            f"/assets/{asset['id']}/process",
            headers={"Idempotency-Key": "repeat-video-" + uuid.uuid4().hex},
        )
        _, cached_time = wait(cached, seconds=300)
        report["timings"]["reprocess_seconds"] = cached_time
        chat = call(
            "POST",
            f"/courses/{course['id']}/conversations",
            json={"title": "实习准备建议核对", "assetId": asset["id"]},
        )
        # Begin batch generation, then submit an interactive question while it is running.
        analysis = call(
            "POST",
            f"/courses/{course['id']}/analysis",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={
                "assetId": asset["id"],
                "mode": "NOTES",
                "goal": "整理视频中项目准备、八股与算法学习的方法，保留出处。",
            },
        )
        time.sleep(2)
        asked = call(
            "POST",
            f"/conversations/{chat['id']}/messages",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={"question": "视频中建议怎样准备简历项目？请结合原话说明。"},
        )
        answered, answer_time = wait(asked, seconds=300)
        answer = json.loads(answered["result"])
        report["timings"]["question_during_notes_seconds"] = answer_time
        report["answer"] = {k: answer.get(k) for k in ["answer", "answer_type", "citations"]}
        check(
            "real DeepSeek grounded question with source quotes",
            bool(answer.get("citations")) and bool(answer.get("answer")),
        )
        notes, notes_time = wait(analysis, seconds=1200)
        report["timings"]["notes_remaining_wait_seconds"] = notes_time
        check("complete learning materials generated", bool(json.loads(notes["result"]).get("chapters")))
        report["status"] = "completed"
        save()
    except Exception as error:  # noqa: BLE001 - preserve the actual integration failure
        report["status"] = "failed"
        report["error"] = {"type": type(error).__name__, "message": str(error)[:1200]}
        save()
        raise
    finally:
        client.close()


if __name__ == "__main__":
    main()

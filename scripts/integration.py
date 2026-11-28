"""Exercise the running HTTP product; test accounts/results stay private.

Uses real configured middleware/media/models. No credentials are printed.
"""

import hashlib
import json
import secrets
import time
import uuid
from pathlib import Path

import httpx
from videoatlas.config import load

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / ".local" / "verification"
PRIVATE.mkdir(parents=True, exist_ok=True)
REPORT = PRIVATE / "integration.json"


class Harness:
    def __init__(self):
        self.client = httpx.Client(base_url=load().control_url, timeout=120)
        self.report = {
            "started": time.time(),
            "checks": [],
            "jobs": [],
            "fixtures": "authored synthetic Chinese TTS/slides",
        }

    def save(self):
        REPORT.write_text(json.dumps(self.report, ensure_ascii=False, indent=2), encoding="utf-8")

    def check(self, name, condition):
        self.report["checks"].append({"name": name, "passed": bool(condition)})
        self.save()
        if not condition:
            raise AssertionError(name)
        print("PASS", name, flush=True)

    def call(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        if response.is_error:
            raise RuntimeError(f"{method} {path} status={response.status_code}: {response.text[:300]}")
        return response.json() if response.content else None

    def account(self, persist=False):
        credentials = {
            "email": "verify-" + uuid.uuid4().hex + "@example.test",
            "password": secrets.token_urlsafe(24),
        }
        response = self.call(
            "POST",
            "/api/auth/register",
            json=credentials,
        )
        self.client.headers["Authorization"] = "Bearer " + response["token"]
        if persist:
            (PRIVATE / "test-account.json").write_text(json.dumps(credentials), encoding="utf-8")
        return response

    def wait(self, job, seconds=900):
        job_id = job["id"]
        deadline = time.monotonic() + seconds
        stage = None
        while time.monotonic() < deadline:
            row = self.call("GET", "/api/jobs/" + job_id)
            current = (row["state"], row.get("stage"))
            if current != stage:
                print("JOB", row["kind"], current, flush=True)
                stage = current
            if row["state"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                self.report["jobs"].append(
                    {k: row.get(k) for k in ["id", "kind", "state", "error_code", "attempts"]}
                )
                self.save()
                if row["state"] != "SUCCEEDED":
                    raise AssertionError(f"Job {job_id} {row['state']}: {row.get('error_code')}")
                return json.loads(row["result"])
            time.sleep(2)
        raise TimeoutError(job_id)

    def upload(self, course, path, kind):
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        part_size = 5 * 1024 * 1024
        session = self.call(
            "POST",
            "/api/uploads",
            json={
                "courseId": course,
                "name": path.name,
                "kind": kind,
                "size": len(content),
                "parts": (len(content) + part_size - 1) // part_size,
                "sha256": digest,
            },
        )
        upload = session["id"]
        for i, start in enumerate(range(0, len(content), part_size)):
            part = content[start : start + part_size]
            self.call(
                "PUT",
                f"/api/uploads/{upload}/parts/{i}",
                content=part,
                headers={
                    "X-Content-SHA256": hashlib.sha256(part).hexdigest(),
                    "Content-Type": "application/octet-stream",
                },
            )
            if i == 0:
                status = self.call("GET", "/api/uploads/" + upload)
                self.check(
                    "upload resume lists verified part " + path.name,
                    len(status["parts"]) == 1,
                )
        first = self.call("POST", f"/api/uploads/{upload}/complete")
        repeated = self.call("POST", f"/api/uploads/{upload}/complete")
        self.check("complete is idempotent " + path.name, first["id"] == repeated["id"])
        job = self.call(
            "POST",
            f"/api/assets/{first['id']}/process",
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        result = self.wait(job)
        spans = self.call("GET", f"/api/assets/{first['id']}/spans")
        self.check("media produces evidence " + path.name, bool(spans))
        self.report.setdefault("assets", []).append(
            {
                "id": first["id"],
                "name": path.name,
                "span_count": len(spans),
                "sources": sorted({s["source"] for s in spans}),
                "retrieval_backend": result.get("retrieval_backend"),
            }
        )
        self.save()
        return first, spans

    def run(self):
        self.check("Java health", self.call("GET", "/actuator/health")["status"] == "UP")
        self.account(persist=True)
        budget_before = self.call("GET", "/api/budget")
        course = self.call(
            "POST",
            "/api/courses",
            json={"title": "真实集成验收 " + uuid.uuid4().hex[:6]},
        )["id"]
        self.report["course"] = course
        manifest = json.loads((ROOT / ".local/fixtures/manifest.json").read_text(encoding="utf-8"))
        assets = []
        for fixture in manifest:
            assets.append(self.upload(course, Path(fixture["video"]), "VIDEO"))
        first, spans = assets[0]
        playback = self.call("POST", f"/api/assets/{first['id']}/playback")
        media = self.client.get(playback["url"], headers={"Range": "bytes=0-1023"})
        self.check(
            "S3 signed media byte range",
            media.status_code == 206 and len(media.content) == 1024,
        )
        key = uuid.uuid4().hex
        chat = self.call("POST", f"/api/courses/{course}/conversations", json={"title": "跨视频问答"})["id"]
        question = {"question": "缓存更新和转账失败分别应该如何处理？结合两个视频回答。"}
        job = self.call(
            "POST",
            f"/api/conversations/{chat}/messages",
            headers={"Idempotency-Key": key},
            json=question,
        )
        repeated = self.call(
            "POST",
            f"/api/conversations/{chat}/messages",
            headers={"Idempotency-Key": key},
            json=question,
        )
        self.check("question idempotency", repeated["id"] == job["id"])
        answer = self.wait(job)
        self.check(
            "live answer has grounded citations",
            answer.get("answer_type") == "grounded" and bool(answer.get("citations")),
        )
        self.report["answer"] = answer
        messages = self.call("GET", f"/api/conversations/{chat}/messages")
        self.check("conversation persisted exactly once", len(messages) == 2)
        analysis = self.call(
            "POST",
            f"/api/courses/{course}/analysis",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={"mode": "NOTES"},
        )
        notes = self.wait(analysis)
        artifacts = self.call("GET", f"/api/courses/{course}/artifacts")
        artifact = next(a for a in artifacts if a["job_id"] == analysis["id"])
        exported = self.client.get(f"/api/artifacts/{artifact['id']}/export")
        self.check(
            "generated notes can export",
            exported.status_code == 200 and len(exported.content) > 50,
        )
        self.call(
            "PUT",
            f"/api/artifacts/{artifact['id']}",
            json={"revision": 1, "markdown": notes["markdown"] + "\n\n个人复习记录。"},
        )
        conflict = self.client.put(
            f"/api/artifacts/{artifact['id']}",
            json={"revision": 1, "markdown": "过期编辑"},
        )
        self.check("note concurrent edit rejected", conflict.status_code == 409)
        self.check(
            "whole-source batch generation complete",
            notes.get("coverage", {}).get("batches_completed", 0) > 0
            and notes["coverage"]["batches_completed"] == notes["coverage"]["batches_total"],
        )
        self.report["notes"] = notes
        self.extended(course, first, spans, chat, artifact)
        self.report["budget_before"] = budget_before
        self.report["budget_after"] = self.call("GET", "/api/budget")
        original = self.client.headers["Authorization"]
        self.account()
        response = self.client.get(f"/api/assets/{first['id']}/spans")
        self.check("other account cannot read evidence", response.status_code == 404)
        response = self.client.get("/api/jobs/" + job["id"])
        self.check("other account cannot read jobs", response.status_code == 404)
        self.client.headers["Authorization"] = original
        self.report["finished"] = time.time()
        self.save()

    def extended(self, course, first, spans, chat, artifact):
        versions = self.call("GET", f"/api/artifacts/{artifact['id']}/revisions")
        self.check("artifact retains both revisions", len(versions) == 2)
        followup = self.call(
            "POST",
            f"/api/conversations/{chat}/messages",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={"question": "刚才说的转账失败时，为什么扣款不能保留？"},
        )
        answer = self.wait(followup)
        self.check("follow-up result persisted with citations", bool(answer.get("citations")))
        unrelated = self.call(
            "POST",
            f"/api/conversations/{chat}/messages",
            headers={"Idempotency-Key": uuid.uuid4().hex},
            json={"question": "只依据上传资料，课程给出的火星大气压力精确值是多少？不要用常识猜测。"},
        )
        answer = self.wait(unrelated)
        self.check("uncovered question abstains", answer.get("answer_type") == "insufficient")
        process = self.call(
            "POST",
            f"/api/assets/{first['id']}/process",
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        self.call("POST", f"/api/jobs/{process['id']}/cancel")
        row = self.call("GET", f"/api/jobs/{process['id']}")
        self.check("cancel fences active job", row["state"] == "CANCELLED")
        retried = self.call("POST", f"/api/jobs/{process['id']}/retry")
        self.wait(retried)
        self.check("retry retains job identity", retried["id"] == process["id"])
        historical = self.call("GET", f"/api/assets/{first['id']}/spans?revision=1")
        self.check("reparse retains historical evidence", historical == spans)
        span = spans[0]
        correction = self.call(
            "POST",
            f"/api/assets/{first['id']}/corrections",
            json={
                "revision": 2,
                "spanId": span["span_id"],
                "text": span["text_body"] + "（人工核对）",
            },
        )
        self.wait(correction)
        revised = self.call("GET", f"/api/assets/{first['id']}/spans")
        self.check(
            "correction produces revision three after reparse",
            all(s["revision"] == 3 for s in revised) and any("人工核对" in s["text_body"] for s in revised),
        )
        conflict = self.client.post(
            f"/api/assets/{first['id']}/corrections",
            json={"revision": 1, "spanId": span["span_id"], "text": "过期修订"},
        )
        self.check("stale correction rejected", conflict.status_code == 409)
        subtitles = PRIVATE / "consistency.srt"
        subtitles.write_text(
            "1\n00:00:01,000 --> 00:00:05,000\n通知消费需要通过业务唯一键防止重复处理。\n",
            encoding="utf-8",
        )
        self.upload(course, subtitles, "SUBTITLE")
        from PIL import Image, ImageDraw, ImageFont

        image = Image.new("RGB", (1200, 600), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 38)
        draw.multiline_text(
            (60, 80),
            "课程课件：消息可靠性\n业务提交与发送消息使用 Outbox。\n消费者重复收到通知时需要幂等处理。",
            font=font,
            fill="black",
            spacing=30,
        )
        pdf = PRIVATE / "message-handout.pdf"
        image.save(pdf, "PDF")
        _, pages = self.upload(course, pdf, "PDF")
        self.check("scanned PDF OCR keeps page numbers", all(p["page_no"] == 1 for p in pages))
        signed = self.call("POST", f"/api/assets/{first['id']}/playback")["url"]
        self.check(
            "tampered media signature denied",
            self.client.get(signed + "0").status_code == 401,
        )
        self.check(
            "invalid range rejected",
            self.client.get(signed, headers={"Range": "bytes=999999999999-"}).status_code == 416,
        )


if __name__ == "__main__":
    Harness().run()

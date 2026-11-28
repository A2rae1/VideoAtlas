"""Exercise Linux Java/Python containers with real MQ, S3, media and model calls."""

import json
import subprocess
import time

import httpx
from integration import PRIVATE, ROOT, Harness
from videoatlas.config import load


def main():
    h = Harness()
    h.save = lambda: (PRIVATE / "containers.json").write_text(
        json.dumps(h.report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    h.check("container Java health", h.call("GET", "/actuator/health")["status"] == "UP")
    health = httpx.get(load().worker_url + "/health").json()
    h.check("container worker lanes alive", health["worker_alive"])
    h.account()
    course = h.call("POST", "/api/courses", json={"title": "Linux容器验收"})["id"]
    fixture = ROOT / ".local/fixtures/cache.mp4"
    asset, spans = h.upload(course, fixture, "VIDEO")
    h.check("Linux real ASR and OCR", {"ASR", "OCR"} <= {s["source"] for s in spans})
    playback = h.call("POST", f"/api/assets/{asset['id']}/playback")
    response = h.client.get(playback["url"], headers={"Range": "bytes=0-1023"})
    h.check("container S3 range playback", response.status_code == 206 and len(response.content) == 1024)
    chat = h.call("POST", f"/api/courses/{course}/conversations", json={"title": "容器问答"})["id"]
    job = h.call(
        "POST",
        f"/api/conversations/{chat}/messages",
        headers={"Idempotency-Key": "container-smoke"},
        json={"question": "缓存未命中时应该怎样读取数据？"},
    )
    result = h.wait(job)
    h.check(
        "container real model answer grounded",
        result["answer_type"] == "grounded" and bool(result["citations"]),
    )
    h.report["budget"] = h.call("GET", "/api/budget")
    subprocess.run(["docker", "restart", "videoatlas-control-1"], check=True, capture_output=True, timeout=45)
    deadline = time.monotonic() + 70
    while time.monotonic() < deadline:
        try:
            if h.call("GET", "/actuator/health")["status"] == "UP":
                break
        except (httpx.HTTPError, RuntimeError):
            pass
        time.sleep(1)
    messages = h.call("GET", f"/api/conversations/{chat}/messages")
    h.check("container restart retains DB and signing identity", len(messages) == 2)
    h.report["finished"] = time.time()
    h.save()


if __name__ == "__main__":
    main()

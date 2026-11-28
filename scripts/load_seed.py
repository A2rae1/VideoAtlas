"""Create ten isolated test owners with uploaded subtitles; no paid model work."""

import hashlib
import json
import uuid
from pathlib import Path

import httpx
from videoatlas.config import load

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / ".local/verification"


def main():
    client = httpx.Client(base_url=load().control_url, timeout=40)

    def call(method, path, **kwargs):
        response = client.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else None

    rows = []
    body = "1\n00:00:01,000 --> 00:00:03,000\n通知重复消费需要幂等。\n".encode()
    digest = hashlib.sha256(body).hexdigest()
    for _ in range(10):
        auth = call(
            "POST",
            "/api/auth/register",
            json={"email": "load-" + uuid.uuid4().hex + "@example.test", "password": uuid.uuid4().hex},
        )
        client.headers["Authorization"] = "Bearer " + auth["token"]
        course = call("POST", "/api/courses", json={"title": "受理与幂等负载验收"})["id"]
        assets = []
        for _ in range(2):
            session = call(
                "POST",
                "/api/uploads",
                json={
                    "courseId": course,
                    "name": "load.srt",
                    "kind": "SUBTITLE",
                    "size": len(body),
                    "parts": 1,
                    "sha256": digest,
                },
            )
            call(
                "PUT",
                f"/api/uploads/{session['id']}/parts/0",
                content=body,
                headers={"X-Content-SHA256": digest},
            )
            asset = call("POST", f"/api/uploads/{session['id']}/complete")["id"]
            assets.append(asset)
        rows.append({"token": auth["token"], "course": course, "assets": assets})
    (PRIVATE / "load-seed.json").write_text(json.dumps(rows), encoding="utf-8")
    print("Prepared ten load-test accounts and subtitle assets")


if __name__ == "__main__":
    main()

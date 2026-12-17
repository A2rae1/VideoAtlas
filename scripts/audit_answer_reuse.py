"""Live, loopback-only ASK reuse probe with disposable subtitle courses."""

import hashlib
import json
import time
import uuid
from pathlib import Path

import httpx
from videoatlas.config import load
from videoatlas.files import atomic_json


def uid():
    return uuid.uuid4().hex


def probe(client):
    def call(method, path, **kwargs):
        response = client.request(method, path, **kwargs).raise_for_status()
        return response.json() if response.content else None

    def run(path, body=None):
        start = time.monotonic()
        job = call("POST", path, json=body, headers={"Idempotency-Key": uid()})
        timeline = {}
        while job["state"] not in ("SUCCEEDED", "FAILED", "CANCELLED"):
            timeline.setdefault(job["state"], round(time.monotonic() - start, 3))
            if time.monotonic() - start > 180:
                call("POST", f"jobs/{job['id']}/cancel")
                raise TimeoutError(job["id"])
            time.sleep(0.05)
            job = call("GET", f"jobs/{job['id']}")
        if job["state"] != "SUCCEEDED":
            raise RuntimeError(job["id"], job["state"], job.get("error"))
        return job, round(time.monotonic() - start, 3), timeline

    auth = call("POST", "auth/register", json={"email": uid() + "@example.test", "password": uid()})
    client.headers["Authorization"] = "Bearer " + auth["token"]
    course = call("POST", "courses", json={"title": "引用与用量核验"})["id"]
    report = Path(".local/verification") / f"reuse-{uid()}.json"
    print(report, flush=True)
    rows = []
    for minutes in (37, 52):
        data = f"1\n00:00:01,000 --> 00:00:06,000\n报名成功后，订单支付期限为{minutes}分钟，超时系统自动取消订单。\n".encode()
        sha = hashlib.sha256(data).hexdigest()
        upload = call(
            "POST",
            "uploads",
            json=dict(
                courseId=course, name="lesson.srt", kind="SUBTITLE", size=len(data), parts=1, sha256=sha
            ),
        )["id"]
        call(
            "PUT",
            f"uploads/{upload}/parts/0",
            content=data,
            headers={"X-Content-SHA256": sha, "Content-Type": "application/octet-stream"},
        )
        asset = call("POST", f"uploads/{upload}/complete")["id"]
        run(f"assets/{asset}/process")
        for case in ["first", *(["repeat"] * 8), "history"] if minutes == 37 else ["changed_source"]:
            if case != "history":
                chat = call(
                    "POST", f"courses/{course}/conversations", json={"title": case, "assetId": asset}
                )["id"]
            job, elapsed, timeline = run(
                f"conversations/{chat}/messages", {"question": "报名成功后订单支付期限是多少分钟？"}
            )
            result = json.loads(job["result"])
            usage = call("GET", f"jobs/{job['id']}/usage")
            row = dict(
                case=case,
                job=job["id"],
                seconds=elapsed,
                observed_states=timeline,
                result=result,
                usage=usage,
                budget=call("GET", "budget"),
            )
            rows.append(row)
            atomic_json(report, rows)
            print(case, elapsed, len(usage), result.get("answer_type"), timeline, flush=True)
            assert result["answer_type"] == "grounded" and result["citations"]
            assert all(c["asset_id"] == asset for c in result["citations"])
            assert any(str(minutes) in c["quote"] for c in result["citations"])
            assert bool(usage) == (case != "repeat")
            assert all(u["state"] == "SETTLED" for u in usage)
            if case == "repeat":
                assert row["budget"] == rows[0]["budget"]
                assert result == rows[0]["result"] and job["id"] != rows[0]["job"]


if __name__ == "__main__":
    settings = load()
    if (
        httpx.URL(settings.control_url).host not in ("localhost", "127.0.0.1")
        or not settings.live_model_enabled
    ):
        raise RuntimeError("Requires a live local control plane")
    with httpx.Client(base_url=settings.control_url + "/api/", timeout=40, trust_env=False) as client:
        probe(client)

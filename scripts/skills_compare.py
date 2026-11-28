"""Real paired all-catalog versus routed capability context experiment."""

import json
import subprocess
import time
import uuid

from integration import PRIVATE, ROOT, Harness


def restart(policy):
    with (PRIVATE / "skills-worker.log").open("ab") as output:
        subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-File",
                str(ROOT / "scripts/worker-control.ps1"),
                "-Action",
                "restart",
                "-SkillContext",
                policy,
            ],
            stdout=output,
            stderr=output,
            check=True,
            timeout=40,
        )


def main():
    h = Harness()
    h.save = lambda: None
    origin = json.loads((PRIVATE / "integration.json").read_text(encoding="utf-8"))
    auth = h.call(
        "POST",
        "/api/auth/login",
        json=json.loads((PRIVATE / "test-account.json").read_text(encoding="utf-8")),
    )
    h.client.headers["Authorization"] = "Bearer " + auth["token"]
    assets = {row["name"]: row["id"] for row in origin["assets"]}
    cases = [
        ("ASK", "缓存没有命中时怎样取数？", None),
        ("ASK", "转账入账失败怎么办？", None),
        ("ASK", "更新数据时先后顺序是什么？", None),
        ("ASK", "比较缓存删除失败和重复通知消费的处理要求。", None),
        ("NOTES", "整理缓存读取与更新的学习要点。", assets["cache.mp4"]),
        ("OUTLINE", "梳理转账事务、可见性与索引的关系。", assets["transactions.mp4"]),
        ("QUIZ", "围绕缓存读取、更新与删除失败生成自测题。", assets["cache.mp4"]),
        ("REVIEW", "区分缓存处理的直接结论、适用边界和补充解释。", assets["cache.mp4"]),
    ]
    report = {
        "run": uuid.uuid4().hex,
        "cases": cases,
        "policies": {},
        "scope": "8 paired synthetic development tasks; token/latency observations and contract checks, not universal speed or semantic success claims",
    }
    path = PRIVATE / "skills-comparison.json"

    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        for policy in ["all", "routed"]:
            restart(policy)
            rows = []
            report["policies"][policy] = rows
            save()
            for i, (mode, question, asset) in enumerate(cases):
                started = time.monotonic()
                key = f"skill-{report['run']}-{policy}-{i}"
                if mode == "ASK":
                    chat = h.call(
                        "POST",
                        f"/api/courses/{origin['course']}/conversations",
                        json={"title": f"能力对照 {policy} {i}"},
                    )["id"]
                    job = h.call(
                        "POST",
                        f"/api/conversations/{chat}/messages",
                        headers={"Idempotency-Key": key},
                        json={"question": question},
                    )
                else:
                    job = h.call(
                        "POST",
                        f"/api/courses/{origin['course']}/analysis",
                        headers={"Idempotency-Key": key},
                        json={"mode": mode, "goal": question, "assetId": asset},
                    )
                try:
                    result = h.wait(job)
                    valid = bool(result.get("citations")) and (
                        mode != "QUIZ" or 2 <= len(result.get("questions", [])) <= 4
                    )
                    error = None
                except AssertionError as failure:
                    valid = False
                    error = str(failure)
                usage = h.call("GET", f"/api/jobs/{job['id']}/usage")
                rows.append(
                    {
                        "mode": mode,
                        "job": job["id"],
                        "contract_valid": valid,
                        "error": error,
                        "seconds": round(time.monotonic() - started, 3),
                        "calls": len(usage),
                        "input_tokens": sum(u.get("prompt_tokens") or 0 for u in usage),
                        "output_tokens": sum(u.get("completion_tokens") or 0 for u in usage),
                    }
                )
                save()
                print(policy, mode, "valid=" + str(valid), flush=True)
    finally:
        restart("routed")
    report["summary"] = {
        policy: {
            "contract_valid": sum(r["contract_valid"] for r in rows),
            "input_tokens": sum(r["input_tokens"] for r in rows),
            "output_tokens": sum(r["output_tokens"] for r in rows),
            "seconds": round(sum(r["seconds"] for r in rows), 3),
        }
        for policy, rows in report["policies"].items()
    }
    save()
    print(json.dumps(report["summary"]), flush=True)


if __name__ == "__main__":
    main()

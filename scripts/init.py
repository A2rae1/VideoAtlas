import json
import secrets
from pathlib import Path

from dotenv import dotenv_values

root = Path(__file__).resolve().parents[1]
env = root / ".env"
current = dotenv_values(env) if env.exists() else {}
private = root / ".local"
private.mkdir(exist_ok=True)
generated = {
    key: secrets.token_urlsafe(36)
    for key in [
        "ATLAS_JWT",
        "ATLAS_INTERNAL_TOKEN",
        "ATLAS_DB_ROOT_PASSWORD",
        "ATLAS_DB_PASSWORD",
        "ATLAS_S3_SECRET",
        "ATLAS_METRICS_TOKEN",
        "ATLAS_GRAFANA_PASSWORD",
    ]
}
defaults = {
    "ATLAS_PORT": "8096",
    "ATLAS_CONTROL_URL": "http://127.0.0.1:8096",
    "ATLAS_DB_URL": "jdbc:mysql://127.0.0.1:13408/videoatlas?connectionTimeZone=UTC&forceConnectionTimeZoneToSession=true",
    "ATLAS_DB_USER": "videoatlas",
    "ATLAS_DATA": (private / "control").as_posix(),
    "ATLAS_WORKER_DATA": (private / "worker").as_posix(),
    "ATLAS_STORAGE": "s3",
    "ATLAS_S3_ENDPOINT": "http://127.0.0.1:19020",
    "ATLAS_S3_ACCESS": "videoatlas",
    "ATLAS_S3_BUCKET": "videoatlas",
    "ATLAS_QUEUE": "rocketmq",
    "ATLAS_MQ_NAMESRV": "127.0.0.1:19878",
    "ATLAS_REDIS_ENABLED": "true",
    "ATLAS_REDIS_PORT": "16381",
    "QDRANT_URL": "http://127.0.0.1:16335",
}
additions = {key: value for key, value in (defaults | generated).items() if not current.get(key)}
with env.open("a", encoding="utf-8") as stream:
    stream.write("\n" + "\n".join(f"{key}={value}" for key, value in additions.items()) + "\n")
historic = root.parent / "项目八股/证据/2026-11-08清理/cost-summary.json"
baseline = json.loads(historic.read_text(encoding="utf-8"))
assert baseline["upper_cny"] == 16.08 and baseline["hard_cap"] == 300
(private / "historic-cost.json").write_text(json.dumps(baseline, indent=2), encoding="utf-8")
print("Project configuration prepared. Existing model settings retained; secrets are not displayed.")

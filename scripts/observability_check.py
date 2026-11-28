"""Live Prometheus ingestion, Grafana provision and data proxy checks."""

import json
import time

import httpx
from integration import PRIVATE


def main():
    client = httpx.Client(timeout=15)
    deadline = time.monotonic() + 60
    while True:
        response = client.get(
            "http://127.0.0.1:19090/api/v1/query", params={"query": "videoatlas_service_up"}
        )
        response.raise_for_status()
        data = response.json()["data"]["result"]
        if len(data) == 2 and all(float(row["value"][1]) == 1 for row in data):
            break
        if time.monotonic() > deadline:
            raise TimeoutError("Prometheus did not ingest both service snapshots")
        time.sleep(1)
    deadline = time.monotonic() + 100
    while True:
        try:
            health = client.get("http://127.0.0.1:19300/api/health", timeout=5)
            health.raise_for_status()
            if health.json().get("database") == "ok":
                break
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise TimeoutError("Grafana is not ready")
        time.sleep(1)
    dashboard = client.get("http://127.0.0.1:19300/api/dashboards/uid/videoatlas")
    dashboard.raise_for_status()
    panels = dashboard.json()["dashboard"]["panels"]
    assert len(panels) == 5
    result = client.get(
        "http://127.0.0.1:19300/api/datasources/proxy/uid/videoatlas/api/v1/query",
        params={"query": "videoatlas_jobs"},
    )
    result.raise_for_status()
    assert result.json()["data"]["result"]
    health = client.get("http://127.0.0.1:19300/api/health")
    health.raise_for_status()
    report = {
        "service_snapshots": len(data),
        "both_up": True,
        "dashboard_uid": "videoatlas",
        "panels": len(panels),
        "grafana_prometheus_proxy": True,
        "scope": "one Pushgateway scrape target, two native service snapshots; no claim of two direct scrape targets",
    }
    (PRIVATE / "observability.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("PASS live Prometheus snapshots, five-panel Grafana dashboard and datasource proxy")


if __name__ == "__main__":
    main()

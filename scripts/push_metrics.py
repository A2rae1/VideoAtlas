"""Opt-in local bridge: native loopback services -> Docker Pushgateway.

Only application metrics are published; the read-only token never leaves the
native service requests. The core services keep their loopback-only bindings.
"""

import argparse
import time

import httpx
from videoatlas.config import load


def push(client, settings):
    result = {}
    headers = {"Authorization": "Bearer " + settings.metrics_token.get_secret_value()}
    for name, url in [
        ("videoatlas-control", settings.control_url),
        ("videoatlas-worker", settings.worker_url),
    ]:
        try:
            response = client.get(url + "/internal/metrics", headers=headers)
            response.raise_for_status()
            # Preserve HELP/TYPE lines for the same application metric families.
            lines = [
                line
                for line in response.text.splitlines()
                if line.startswith("videoatlas_")
                or line.startswith("# HELP videoatlas_")
                or line.startswith("# TYPE videoatlas_")
            ]
            up = 1
        except httpx.HTTPError:
            lines = []
            up = 0
        lines += ["# TYPE videoatlas_service_up gauge", "videoatlas_service_up " + str(up)]
        response = client.put(
            "http://127.0.0.1:19091/metrics/job/" + name,
            content=("\n".join(lines) + "\n").encode(),
            headers={"Content-Type": "text/plain; version=0.0.4"},
        )
        response.raise_for_status()
        result[name] = up
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    with httpx.Client(timeout=5) as client:
        settings = load()
        while True:
            try:
                print(push(client, settings), flush=True)
            except httpx.HTTPError as error:
                print("metrics_push_failed", type(error).__name__, flush=True)
            if args.once:
                break
            time.sleep(5)

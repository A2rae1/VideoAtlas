import threading
import time
import uuid

import httpx

from .config import Settings
from .telemetry import headers


class LeaseLost(RuntimeError):
    pass


class SourceChanged(RuntimeError):
    pass


class Control:
    def __init__(self, settings: Settings):
        self.client = httpx.Client(
            base_url=settings.control_url,
            timeout=20,
            headers={"X-Atlas-Internal": settings.internal_token.get_secret_value()},
        )

    def post(self, path: str, body: dict) -> dict:
        response = self.client.post("/internal/" + path, json=body, headers=headers())
        if response.status_code == 409:
            if "任务租约已失效" in response.text:
                raise LeaseLost("Execution no longer owns the task lease")
            if path.startswith("budget/"):
                raise RuntimeError("MODEL_BUDGET_LIMIT")
            if "资料版本" in response.text:
                raise SourceChanged("SOURCE_CHANGED")
            raise LeaseLost(response.text[:200])
        response.raise_for_status()
        return response.json() if response.content else {}

    def complete_ingest(self, job_id: str, body: dict, ensure) -> None:
        # The same generation can publish once. A lost response may hide a
        # successful commit, so repeated transport failures leave lease recovery
        # in charge of an unresolved job instead of marking the import failed.
        for delay in (0.0, 0.25, 0.5):
            if delay:
                time.sleep(delay)
            ensure()
            try:
                self.post(f"jobs/{job_id}/complete", body)
                return
            except httpx.TransportError:
                continue
            except httpx.HTTPStatusError as error:
                if error.response.status_code not in {502, 503, 504}:
                    raise
        raise LeaseLost("Import publication could not be confirmed")


class Lease:
    def __init__(self, control: Control, job: dict, worker: str):
        self.control, self.job, self.worker = control, job, worker
        self.generation = job["generation"]
        self.stopped = threading.Event()
        self.lost = threading.Event()
        self.thread = threading.Thread(target=self._renew, daemon=True)

    def _renew(self):
        while not self.stopped.wait(12):
            try:
                if not self.control.post(f"jobs/{self.job['id']}/heartbeat", self.credentials())["active"]:
                    self.lost.set()
                    break
            except Exception:  # noqa: BLE001 - every uncertain lease renewal must fence the worker
                # Never continue side effects when the control plane cannot confirm ownership.
                self.lost.set()
                break

    def credentials(self) -> dict:
        return {"worker": self.worker, "generation": self.generation}

    def ensure(self):
        deadline = self.job.get("deadline_at", 0)
        if deadline and time.time() * 1000 >= deadline:
            raise LeaseLost("Task deadline reached; the control plane will persist its terminal event")
        if self.lost.is_set() or self.stopped.is_set():
            raise LeaseLost("Execution no longer owns its lease")

    def event(self, kind: str, body: dict):
        self.ensure()
        self.control.post(
            f"jobs/{self.job['id']}/events",
            self.credentials()
            | {
                "key": uuid.uuid4().hex,
                "kind": kind,
                "body": body,
            },
        )

    def progress(self, stage: str, progress: int):
        self.event("status", {"stage": stage, "progress": progress})

    def preview(self, spans: list[dict]):
        self.ensure()
        for start in range(0, len(spans), 200):
            self.control.post(
                f"jobs/{self.job['id']}/preview", self.credentials() | {"spans": spans[start : start + 200]}
            )

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stopped.set()
        self.thread.join(timeout=2)

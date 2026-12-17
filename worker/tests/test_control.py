import httpx
import pytest

from videoatlas import control
from videoatlas.config import Settings


def test_ingest_publication_retries_transient_errors_without_changing_generation(monkeypatch):
    calls = []

    def send(request):
        calls.append(request.content)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError("connection closed", request=request)
        return httpx.Response(503 if len(calls) == 2 else 200)

    monkeypatch.setattr(control.time, "sleep", lambda _: None)
    service = control.Control(Settings(_env_file=None))
    service.client.close()
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(send)) as client:
        service.client = client
        service.complete_ingest("job", {"generation": 3, "worker": "worker"}, lambda: None)
    assert len(calls) == 3
    assert len(set(calls)) == 1


@pytest.mark.parametrize(
    "status, error, attempts", [(503, control.LeaseLost, 3), (400, httpx.HTTPStatusError, 1)]
)
def test_ingest_publication_leaves_uncertain_result_for_lease_recovery(monkeypatch, status, error, attempts):
    calls = []

    def send(request):
        calls.append(request.url)
        return httpx.Response(status)

    monkeypatch.setattr(control.time, "sleep", lambda _: None)
    service = control.Control(Settings(_env_file=None))
    service.client.close()
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(send)) as client:
        service.client = client
        with pytest.raises(error):
            service.complete_ingest("job", {"generation": 3}, lambda: None)
    assert len(calls) == attempts


def test_task_deadline_fences_work_without_waiting_for_a_heartbeat(monkeypatch):
    monkeypatch.setattr(control.time, "time", lambda: 123.0)
    lease = control.Lease(None, {"id": "job", "generation": 1, "deadline_at": 123000}, "worker")
    with pytest.raises(control.LeaseLost, match="deadline"):
        lease.ensure()
    lease.job["deadline_at"] = 123001
    lease.ensure()
    lease.job["deadline_at"] = 0  # legacy job compatibility
    lease.ensure()

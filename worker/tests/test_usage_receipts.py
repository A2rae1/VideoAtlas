import subprocess
import sys
from types import SimpleNamespace

import httpx
import pytest

from videoatlas.usage_receipts import UsageReceipts


def receipt(call="call-a"):
    return {"call": call, "input": 50, "output": 100, "reasoning": 70, "latency": 12}


def pending(store):
    with store.connect() as db:
        return db.execute("SELECT call,state,attempts FROM receipt ORDER BY call").fetchall()


def test_lost_settle_response_replays_same_id_without_double_charging(tmp_path):
    store = UsageReceipts(tmp_path, clock=lambda: 1000)
    charges, requests = set(), []

    def post(path, body):
        requests.append(body)
        charges.add(body["call"])
        if len(requests) == 1:
            raise httpx.ReadTimeout("response lost after commit")

    control = SimpleNamespace(post=post)
    store.record(receipt())
    assert not store.deliver(control, "call-a")
    reopened = UsageReceipts(tmp_path, clock=lambda: 2000)
    assert reopened.replay(control) == 1
    assert len(charges) == 1 and requests == [receipt(), receipt()]
    assert not pending(reopened)


def test_receipt_survives_abrupt_process_exit_and_contains_no_model_output(tmp_path):
    code = """import os,sys
from pathlib import Path
from videoatlas.usage_receipts import UsageReceipts
s=UsageReceipts(Path(sys.argv[1]));s.record({'call':'crashed','input':5,'output':7,'reasoning':2,'latency':10})
os._exit(19)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    assert result.returncode == 19
    store, calls = UsageReceipts(tmp_path), []
    assert store.replay(SimpleNamespace(post=lambda p, b: calls.append(b))) == 1
    assert calls == [{"call": "crashed", "input": 5, "output": 7, "reasoning": 2, "latency": 10}]
    assert not pending(store)


def test_permanent_receipt_failure_is_retained_and_does_not_starve_next_call(tmp_path):
    store = UsageReceipts(tmp_path)
    store.record(receipt("a"))
    store.record(receipt("b"))
    calls = []

    def post(path, body):
        calls.append(body["call"])
        if body["call"] == "a":
            raise RuntimeError("MODEL_BUDGET_LIMIT")

    control = SimpleNamespace(post=post)
    assert store.replay(control) == 1
    assert pending(store) == [("a", "REVIEW", 1)]
    assert not store.deliver(control, "a")
    assert store.replay(control) == 0 and calls == ["a", "b"]


def test_conflicting_and_sensitive_receipts_are_rejected_without_destroying_original(tmp_path):
    store = UsageReceipts(tmp_path)
    store.record(receipt())
    with pytest.raises(ValueError, match="Conflicting"):
        store.record(receipt() | {"output": 120})
    with pytest.raises(ValueError, match="Invalid"):
        store.record(receipt("private") | {"answer": "secret output"})
    with pytest.raises(ValueError, match="not-sent"):
        store.record(receipt("flag") | {"not_sent": "false"})
    assert pending(store) == [("call-a", "PENDING", 0)]


def test_bounded_replay_and_backlog_stop_new_work_without_dropping_receipts(tmp_path, monkeypatch):
    store = UsageReceipts(tmp_path)
    monkeypatch.setattr(store, "MAX_PENDING", 1)
    store.record(receipt("a"))
    store.record(receipt("b"))
    with pytest.raises(RuntimeError, match="USAGE_RECEIPT_BACKLOG"):
        store.ensure_capacity()
    calls = []
    assert store.replay(SimpleNamespace(post=lambda p, b: calls.append(b)), limit=1) == 1
    assert len(calls) == 1 and len(pending(store)) == 1


def test_independent_journals_do_not_deliver_one_receipt_concurrently(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    store, second = UsageReceipts(tmp_path), UsageReceipts(tmp_path)
    store.record(receipt())
    entered, release = threading.Event(), threading.Event()

    def post(path, body):
        entered.set()
        assert release.wait(5)

    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(store.replay, SimpleNamespace(post=post))
        assert entered.wait(5)
        try:
            assert second.replay(SimpleNamespace(post=lambda *args: pytest.fail("duplicate delivery"))) == 0
        finally:
            release.set()
        assert work.result(timeout=5) == 1


def test_control_environment_change_cannot_replay_production_receipts_into_a_test_database(tmp_path):
    production = UsageReceipts.for_control(tmp_path, "http://127.0.0.1:8096")
    production.record(receipt())
    testing = UsageReceipts.for_control(tmp_path, "http://127.0.0.1:18096")
    assert (
        testing.replay(SimpleNamespace(post=lambda *args: pytest.fail("cross-environment settlement"))) == 0
    )
    assert production.stats()["PENDING"]["count"] == 1

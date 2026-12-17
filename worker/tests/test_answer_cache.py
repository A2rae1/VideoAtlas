import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import MagicMock

import pytest

from videoatlas.answer_cache import AnswerCache, answer_key
from videoatlas.config import Settings

PAYLOAD = dict(owner="u", course="c", sources=[dict(id="s", revision=1)], question="what?", history=[])
TEXT = dict(asset_id="s", revision=1, span_id="p1", quote="original", source="ASR")
RESULT = dict(answer_type="grounded", citations=[TEXT], answer="original")


@pytest.mark.parametrize(
    "change",
    [
        dict(citations=[TEXT, dict(TEXT, source="VISUAL", frame_id="job-specific")]),
        dict(citations=[dict(TEXT, source="VISUAL")]),
        dict(citations=[dict(TEXT, frame_id="frame")]),
        dict(citations=[dict(TEXT, revision=2)]),
        dict(citations=[dict(TEXT, revision=True)]),
        dict(citations=[dict(TEXT, quote="")]),
        dict(chapters=[RESULT]),
    ],
)
def test_task_bound_or_unverified_evidence_is_not_replayed(change):
    cache = AnswerCache()
    published = []
    for _ in range(2):
        assert not cache.run("key", PAYLOAD, noop, lambda: RESULT | change, published.append)
    assert published == [RESULT | change] * 2


def noop():
    pass


def test_scope_and_history():
    s = Settings(_env_file=None)
    key = answer_key(PAYLOAD, s)
    assert key == answer_key(dict(PAYLOAD, traceparent="xyz"), s)
    for change in [
        dict(owner="other"),
        dict(course="other"),
        dict(question="why?"),
        dict(sources=[dict(id="s", revision=2)]),
        dict(history=["x"] * 12),
    ]:
        assert key != answer_key(PAYLOAD | change, s)
    for change in [
        dict(deepseek_model="other"),
        dict(deepseek_thinking=False),
        dict(answer_review_enabled=True),
        dict(embedding_revision="2"),
    ]:
        assert key != answer_key(PAYLOAD, s.model_copy(update=change))


def test_concurrent_publish_per_job():
    cache = AnswerCache()
    gate = Barrier(8)
    calls, published = [], []

    def run(i):
        gate.wait(5)

        def compute():
            calls.append(i)
            return RESULT

        return cache.run("key", PAYLOAD, noop, compute, lambda value: published.append((i, value)))

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(run, range(8))) == 7
    assert len(calls) == 1
    assert sorted(published) == [(i, RESULT) for i in range(8)]
    assert len({id(v) for _, v in published}) == 8


def test_publish_failure_and_cancelled_waiter():
    cache = AnswerCache()
    started, release = Event(), Event()

    def fail(*args):
        raise RuntimeError("fenced")

    def compute():
        started.set()
        assert release.wait(5)
        return RESULT

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(cache.run, "key", PAYLOAD, noop, compute, fail)
        assert started.wait(5)
        try:
            with pytest.raises(RuntimeError, match="fenced"):
                cache.run("key", PAYLOAD, fail, compute, fail)
        finally:
            release.set()
        with pytest.raises(RuntimeError, match="fenced"):
            future.result(5)
    assert not cache.run("key", PAYLOAD, noop, lambda: RESULT, lambda r: None)


@pytest.mark.parametrize(
    "change",
    [
        dict(citations=[]),
        dict(citations=[dict(asset_id="other")]),
        dict(answer_type="insufficient"),
        dict(answer="a" * 70000),
    ],
)
def test_not_reused(change):
    cache = AnswerCache()
    for _ in range(2):
        assert not cache.run("k", PAYLOAD, noop, lambda: RESULT | change, lambda r: None)


def test_capacity_and_expiry():
    for cache, keys in [(AnswerCache(limit=1), "aba"), (AnswerCache(ttl=0), "aa")]:
        for key in keys:
            assert not cache.run(key, PAYLOAD, noop, lambda: RESULT, lambda r: None)


def test_worker_republishes_under_current_lease_and_retries_fenced_leader(monkeypatch):
    from videoatlas import worker

    instance = worker.Worker.__new__(worker.Worker)
    instance.settings = Settings(_env_file=None, live_model_enabled=True)
    instance.identity = "test-worker"
    instance.answers = AnswerCache()
    instance.control = MagicMock()
    instance.reason = MagicMock(return_value=RESULT)
    instance.control.post.side_effect = [worker.LeaseLost(), {}, {}, {}]

    def lease_factory(control, job, identity):
        lease = MagicMock()
        lease.__enter__.return_value.credentials.return_value = {"generation": job["generation"]}
        return lease

    monkeypatch.setattr(worker, "Lease", lease_factory)
    for generation in range(1, 5):
        payload = PAYLOAD if generation < 4 else dict(PAYLOAD, owner="another")
        instance.execute(
            dict(id=str(generation), generation=generation, kind="ASK", payload=json.dumps(payload))
        )
    assert instance.reason.call_count == 3
    assert [c.args for c in instance.control.post.call_args_list] == [
        (f"jobs/{i}/complete", {"generation": i, "result": RESULT}) for i in range(1, 5)
    ]

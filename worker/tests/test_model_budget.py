import base64
import io
import itertools
import json
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from videoatlas import llm
from videoatlas.config import Settings


def model(monkeypatch, fail_before=False):
    calls = []

    def post(path, body):
        calls.append((path, body))
        if path == "budget/reserve":
            return {"call": "test-call"}
        if not body.get("not_sent"):
            raise httpx.ConnectError("control unavailable")
        return {}

    lease = SimpleNamespace(
        ensure=lambda: None,
        event=lambda *args: None,
        job={"id": "j"},
        control=SimpleNamespace(post=post),
        credentials=lambda: {"worker": "w", "generation": 3},
    )

    class Response:
        def __enter__(self):
            if fail_before:
                raise httpx.ConnectError("provider unavailable")
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_lines(self):
            yield "data: " + json.dumps(
                {
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                    "choices": [{"delta": {"content": '{"answer":"test"}'}}],
                }
            )
            yield "data: [DONE]"

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def stream(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr(llm.httpx, "Client", Client)
    settings = Settings(_env_file=None, live_model_enabled=True, deepseek_api_key="test-only-placeholder")
    return llm.Model(settings, lease), calls


def test_control_disconnect_after_provider_usage_never_refunds_as_unsent(monkeypatch):
    instance, calls = model(monkeypatch)
    with pytest.raises(llm.ModelControlUnavailable) as caught:
        instance._chat_once([{"role": "user", "content": "test"}], None, False, False)
    assert isinstance(caught.value.__cause__, httpx.ConnectError)
    assert len(calls) == 2
    assert not any(body.get("not_sent") for _, body in calls)


def test_settlement_disconnect_does_not_repeat_successful_paid_inference(monkeypatch):
    instance, calls = model(monkeypatch)
    ticks = itertools.count(step=2)
    monkeypatch.setattr(llm, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))
    with pytest.raises(llm.ModelControlUnavailable):
        instance.chat([{"role": "user", "content": "test"}])
    assert sum(path == "budget/reserve" for path, _ in calls) == 1
    assert sum(path == "budget/settle" for path, _ in calls) == 1


def test_final_event_failure_still_settles_usage_without_repeating_inference(monkeypatch):
    instance, calls = model(monkeypatch)

    def post(path, body):
        calls.append((path, body))
        return {"call": "test-call"} if path == "budget/reserve" else {}

    def event(kind, body):
        if not body.get("reset"):
            raise httpx.ConnectError("answer event disconnected")

    instance.lease.control.post = post
    instance.lease.event = event
    ticks = itertools.count(step=2)
    monkeypatch.setattr(llm, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))
    with pytest.raises(llm.ModelControlUnavailable):
        instance.chat([{"role": "user", "content": "test"}])
    assert sum(path == "budget/reserve" for path, _ in calls) == 1
    assert sum(path == "budget/settle" and body.get("output") == 20 for path, body in calls) == 1


def test_provider_connection_failure_releases_reservation(monkeypatch):
    instance, calls = model(monkeypatch, fail_before=True)
    with pytest.raises(httpx.ConnectError):
        instance._chat_once([{"role": "user", "content": "test"}], None, False, False)
    assert calls[-1][1]["not_sent"] is True


def test_cancel_between_reserve_and_send_releases_without_starting_provider(monkeypatch):
    from videoatlas.control import LeaseLost

    instance, calls = model(monkeypatch)

    def cancelled(*_):
        raise LeaseLost("cancelled after reserve")

    instance.lease.event = cancelled
    monkeypatch.setattr(llm.httpx, "Client", lambda **_: pytest.fail("must not start provider"))
    with pytest.raises(LeaseLost):
        instance._chat_once([{"role": "user", "content": "test"}], None, False, False)
    assert calls[0][1]["worker"] == "w" and calls[0][1]["generation"] == 3
    assert calls[-1] == ("budget/settle", {"call": "test-call", "not_sent": True})


def test_failed_presend_refund_preserves_fencing_error_and_conservative_reserve(monkeypatch):
    from videoatlas.control import LeaseLost

    instance, _ = model(monkeypatch)

    def post(path, body):
        if path == "budget/reserve":
            return {"call": "test-call"}
        raise httpx.ConnectError("control unavailable")

    def cancelled(*_):
        raise LeaseLost("cancelled")

    instance.lease.control.post = post
    instance.lease.event = cancelled
    with pytest.raises(LeaseLost) as caught:
        instance._chat_once([{"role": "user", "content": "test"}], None, False, False)
    assert "release unavailable" in caught.value.__notes__[0]


@pytest.mark.parametrize("reason,expected", [("任务租约已失效", "lease"), ("累计模型预算不足", "budget")])
def test_budget_conflict_distinguishes_fencing_from_exhaustion(reason, expected):
    from videoatlas.control import Control, LeaseLost

    control = Control.__new__(Control)
    control.client = SimpleNamespace(post=lambda *_, **__: httpx.Response(409, json={"error": reason}))
    with pytest.raises(LeaseLost if expected == "lease" else RuntimeError) as caught:
        control.post("budget/reserve", {})
    assert (
        ("lease" in str(caught.value)) if expected == "lease" else str(caught.value) == "MODEL_BUDGET_LIMIT"
    )


@pytest.mark.parametrize("status,attempts", [(401, 1), (503, 3)])
def test_retry_is_bounded_and_auth_errors_are_not_retried(monkeypatch, status, attempts):
    count = []
    warnings = []
    instance = llm.Model(
        None, SimpleNamespace(ensure=lambda: None, event=lambda *args: warnings.append(args))
    )

    def once(*args):
        count.append(1)
        response = httpx.Response(status, request=httpx.Request("POST", "https://example.test"))
        raise httpx.HTTPStatusError("test failure", request=response.request, response=response)

    monkeypatch.setattr(instance, "_chat_once", once)
    ticks = itertools.count(step=2)
    monkeypatch.setattr(llm, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda delay: None))
    with pytest.raises(httpx.HTTPStatusError):
        instance.chat([])
    assert len(count) == attempts
    assert len(warnings) == attempts - 1


def image_message(width=32, height=24):
    image = io.BytesIO()
    Image.new("RGB", (width, height), "gray").save(image, format="JPEG")
    return {
        "type": "image_url",
        "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image.getvalue()).decode()},
    }


def test_multimodal_context_checks_real_images_separately_from_text_budget():
    parts = [{"type": "text", "text": "可见内容？"}] + [image_message() for _ in range(4)]
    llm.bounded_context([{"role": "user", "content": parts}], None)
    with pytest.raises(ValueError, match="count or bytes"):
        llm.bounded_context([{"role": "user", "content": parts + [image_message()]}], None)
    with pytest.raises(ValueError, match="dimensions"):
        llm.bounded_context([{"role": "user", "content": [image_message(2049, 10)]}], None)
    with pytest.raises(ValueError, match="CONTEXT_BUDGET"):
        llm.bounded_context(
            [{"role": "user", "content": [image_message(), {"type": "text", "text": "x" * 18000}]}], None
        )
    llm.bounded_context([{"role": "user", "content": "x" * 23000}], None)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test/private.png",
        "data:image/jpeg;base64,broken!",
        "data:image/jpeg;base64," + base64.b64encode(b"not an image").decode(),
    ],
)
def test_invalid_image_never_reaches_budget_or_provider(monkeypatch, url):
    instance, calls = model(monkeypatch)
    with pytest.raises((ValueError, OSError)):
        instance._chat_once(
            [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
            None,
            False,
            False,
        )
    assert not calls

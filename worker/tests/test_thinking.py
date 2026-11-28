import json
from types import SimpleNamespace

import httpx
import pytest

from videoatlas import llm
from videoatlas.config import Settings


def harness(monkeypatch, responses, thinking=True):
    payloads, control, events = [], [], []

    def post(path, body):
        control.append((path, body))
        return {"call": "call-" + str(len(control))} if path == "budget/reserve" else {}

    class Response:
        def __init__(self, chunks):
            self.chunks = chunks

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_lines(self):
            for item in self.chunks:
                yield "data: " + json.dumps(item)
            yield "data: [DONE]"

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def stream(self, *args, **kwargs):
            payloads.append(kwargs["json"])
            return Response(responses.pop(0))

    monkeypatch.setattr(llm.httpx, "Client", Client)
    settings = Settings(
        _env_file=None,
        live_model_enabled=True,
        deepseek_api_key="test-placeholder",
        deepseek_thinking=thinking,
    )
    lease = SimpleNamespace(
        ensure=lambda: None,
        credentials=lambda: {"worker": "w", "generation": 2},
        job={"id": "j"},
        control=SimpleNamespace(post=post),
        event=lambda *args: events.append(args),
    )
    return llm.Model(settings, lease), payloads, control, events


def terminal(reason="stop", output=100, thinking=70):
    return {
        "choices": [{"delta": {}, "finish_reason": reason}],
        "usage": {
            "prompt_tokens": 50,
            "completion_tokens": output,
            "completion_tokens_details": {"reasoning_tokens": thinking},
        },
    }


def test_thinking_tool_round_trip_preserves_protocol_without_exposing_reasoning(monkeypatch):
    chunks = [
        [
            {"choices": [{"delta": {"reasoning_content": "private-internal-"}}]},
            {
                "choices": [
                    {
                        "delta": {
                            "reasoning_content": "protocol",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "search", "arguments": "{"},
                                }
                            ],
                        }
                    }
                ]
            },
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]}}]},
            terminal("tool_calls"),
        ],
        [
            {"choices": [{"delta": {"reasoning_content": "private-internal-second"}}]},
            {"choices": [{"delta": {"content": '{"answer":"ok"}'}}]},
            terminal(),
        ],
    ]
    model, payloads, control, events = harness(monkeypatch, chunks)
    tools = [{"type": "function", "function": {"name": "search", "parameters": {"type": "object"}}}]
    messages = [{"role": "user", "content": "question"}]
    response = model.chat(messages, tools, force_tools=True)
    assert response["reasoning_content"] == "private-internal-protocol"
    assert response["tool_calls"][0]["function"]["arguments"] == "{}"
    followup = messages + [response, {"role": "tool", "tool_call_id": "call_1", "content": "source"}]
    model.chat(followup, tools)
    assert payloads[1]["messages"][1]["reasoning_content"] == "private-internal-protocol"
    for payload in payloads:
        assert payload["thinking"] == {"type": "enabled"}
        assert payload["reasoning_effort"] == "high" and payload["max_tokens"] == 8192
        assert "temperature" not in payload
        assert payload["tool_choice"] == "auto"
    reserves = [body for path, body in control if path == "budget/reserve"]
    assert all(r["profile"] == "thinking-high-8k" for r in reserves)
    settlements = [body for path, body in control if path == "budget/settle"]
    assert all(s["output"] == 100 and s["reasoning"] == 70 for s in settlements)
    assert "private-internal" not in json.dumps(events)


def test_disabled_mode_keeps_standard_protocol_and_ordinary_answer(monkeypatch):
    model, payloads, control, _ = harness(
        monkeypatch,
        [[{"choices": [{"delta": {"content": '{"answer":"ok"}'}}]}, terminal(thinking=0)]],
        thinking=False,
    )
    response = model.chat([{"role": "user", "content": "question"}])
    assert "reasoning_content" not in response
    assert payloads[0]["thinking"] == {"type": "disabled"} and payloads[0]["max_tokens"] == 1600
    assert payloads[0]["temperature"] == 0.15 and "reasoning_effort" not in payloads[0]
    assert control[0][1]["profile"] == "standard"


def test_truncated_thinking_is_settled_but_never_retried_or_published_as_answer(monkeypatch):
    model, payloads, control, events = harness(
        monkeypatch,
        [
            [
                {"choices": [{"delta": {"reasoning_content": "private unfinished"}}]},
                terminal("length", 8192, 8192),
            ]
        ],
    )
    with pytest.raises(RuntimeError, match="MODEL_OUTPUT_LIMIT"):
        model.chat([{"role": "user", "content": "question"}])
    assert len(payloads) == 1
    assert control[-1][0] == "budget/settle" and control[-1][1]["output"] == 8192
    assert not control[-1][1].get("not_sent")
    assert "private unfinished" not in json.dumps(events)


def test_large_retained_reasoning_counts_toward_context_before_any_reservation(monkeypatch):
    model, payloads, control, _ = harness(monkeypatch, [])
    with pytest.raises(ValueError, match="CONTEXT_BUDGET_EXCEEDED"):
        model.chat([{"role": "assistant", "content": None, "reasoning_content": "x" * 25000}])
    assert not payloads and not control


@pytest.mark.parametrize("thinking,finalize,choice", [(False, False, "required"), (True, True, "none")])
def test_force_and_finalization_tool_controls_are_mode_compatible(monkeypatch, thinking, finalize, choice):
    model, payloads, _, _ = harness(
        monkeypatch,
        [[{"choices": [{"delta": {"content": '{"answer":"ok"}'}}]}, terminal(thinking=0)]],
        thinking,
    )
    tools = [{"type": "function", "function": {"name": "search", "parameters": {"type": "object"}}}]
    model.chat([{"role": "user", "content": "question"}], tools, force_tools=True, finalize=finalize)
    assert payloads[0]["tool_choice"] == choice


def test_streaming_request_rejection_retains_error_body_and_conservative_reserve(monkeypatch):
    real_client = httpx.Client
    model, _, control, _ = harness(monkeypatch, [])
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            400, stream=httpx.ByteStream(b'{"error":{"message":"tool choice rejected"}}'), request=request
        )
    )
    monkeypatch.setattr(llm.httpx, "Client", lambda **kwargs: real_client(transport=transport, **kwargs))
    with pytest.raises(httpx.HTTPStatusError) as failure:
        model.chat([{"role": "user", "content": "question"}])
    assert failure.value.response.json()["error"]["message"] == "tool choice rejected"
    assert len(control) == 1 and control[0][0] == "budget/reserve"


def test_midstream_event_disconnect_does_not_restart_provider_or_refund_unknown_usage(monkeypatch):
    model, payloads, control, _ = harness(
        monkeypatch,
        [[{"choices": [{"delta": {"content": json.dumps({"answer": "x" * 100})}}]}, terminal()]],
    )

    def event(kind, body):
        if not body.get("reset"):
            raise httpx.ReadTimeout("control events unavailable")

    model.lease.event = event
    with pytest.raises(llm.ModelControlUnavailable):
        model.chat([{"role": "user", "content": "question"}])
    assert len(payloads) == 1
    assert [path for path, _ in control] == ["budget/reserve"]


def test_failed_budget_reserve_is_not_treated_as_provider_service_unavailability(monkeypatch):
    model, payloads, _, _ = harness(monkeypatch, [])

    def unavailable(path, body):
        response = httpx.Response(503, request=httpx.Request("POST", "http://control.test/internal/" + path))
        response.raise_for_status()

    model.lease.control.post = unavailable
    with pytest.raises(llm.ModelControlUnavailable) as failure:
        model.chat([{"role": "user", "content": "question"}])
    assert isinstance(failure.value.__cause__, httpx.HTTPStatusError)
    assert not payloads


def test_successful_model_returns_with_durable_usage_when_settlement_is_temporarily_unavailable(
    monkeypatch, tmp_path
):
    from videoatlas.usage_receipts import UsageReceipts

    model, payloads, control, _ = harness(
        monkeypatch,
        [[{"choices": [{"delta": {"content": '{"answer":"ok"}'}}]}, terminal()]],
    )
    model.receipts = UsageReceipts(tmp_path)
    original = model.lease.control.post

    def post(path, body):
        if path == "budget/settle":
            raise httpx.ConnectError("control disconnected")
        return original(path, body)

    model.lease.control.post = post
    assert model.chat([{"role": "user", "content": "question"}])["content"] == '{"answer":"ok"}'
    assert len(payloads) == 1 and len(control) == 1
    with model.receipts.connect() as db:
        row = db.execute("SELECT body FROM receipt").fetchone()
    assert json.loads(row[0])["output"] == 100
    restored = UsageReceipts(tmp_path, clock=lambda: 10**12)
    assert restored.replay(SimpleNamespace(post=original)) == 1


def test_stream_close_failure_after_usage_preserves_receipt_without_restarting_inference(
    monkeypatch, tmp_path
):
    from contextlib import contextmanager

    from videoatlas.usage_receipts import UsageReceipts

    model, payloads, control, _ = harness(
        monkeypatch,
        [[{"choices": [{"delta": {"content": '{"answer":"ok"}'}}]}, terminal()]],
    )
    model.receipts = UsageReceipts(tmp_path)
    original = llm.httpx.Client

    class BrokenClose(original):
        @contextmanager
        def stream(self, *args, **kwargs):
            with super().stream(*args, **kwargs) as response:
                yield response
            raise httpx.ReadError("connection failed after final usage")

    monkeypatch.setattr(llm.httpx, "Client", BrokenClose)
    with pytest.raises(RuntimeError, match="MODEL_STREAM_INTERRUPTED_AFTER_USAGE"):
        model.chat([{"role": "user", "content": "question"}])
    assert len(payloads) == 1 and len(control) == 1
    assert model.receipts.stats()["PENDING"]["count"] == 1
    assert model.receipts.replay(model.lease.control) == 1


def test_incomplete_usage_cannot_be_settled_as_a_zero_input_call(monkeypatch, tmp_path):
    from videoatlas.usage_receipts import UsageReceipts

    model, payloads, control, _ = harness(
        monkeypatch,
        [
            [
                {"choices": [{"delta": {"content": '{"answer":"ok"}'}}]},
                {"choices": [], "usage": {"completion_tokens": 100}},
            ]
        ],
    )
    model.receipts = UsageReceipts(tmp_path)
    with pytest.raises(RuntimeError, match="MODEL_USAGE_INVALID"):
        model.chat([{"role": "user", "content": "question"}])
    assert len(payloads) == 1 and len(control) == 1
    assert not model.receipts.stats()


def test_usage_is_retained_when_lease_is_lost_at_the_final_packet(monkeypatch, tmp_path):
    from videoatlas.control import LeaseLost
    from videoatlas.usage_receipts import UsageReceipts

    model, payloads, control, _ = harness(
        monkeypatch,
        [[{"choices": [{"delta": {"content": '{"answer":"ok"}'}}]}, terminal()]],
    )
    model.receipts = UsageReceipts(tmp_path)
    record = model.receipts.record
    lost = []

    def persist(body):
        record(body)
        lost.append(True)

    def ensure():
        if lost:
            raise LeaseLost("cancelled at usage")

    model.receipts.record = persist
    model.lease.ensure = ensure
    with pytest.raises(LeaseLost):
        model.chat([{"role": "user", "content": "question"}])
    assert len(payloads) == 1 and len(control) == 1
    assert model.receipts.stats()["PENDING"]["count"] == 1
    assert model.receipts.replay(model.lease.control) == 1

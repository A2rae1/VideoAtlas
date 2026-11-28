import hashlib
import json
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from videoatlas.agent import Agent, validate_result
from videoatlas.config import Settings
from videoatlas.visual import VisualReader


def receipt(identity="f", at=20000):
    return {
        "frame_id": identity,
        "asset_id": "v",
        "asset_name": "video",
        "revision": 1,
        "source": "VISUAL",
        "start_ms": at,
        "end_ms": at,
        "frame_sha": "a" * 64,
        "video_sha": "b" * 64,
        "quote": "画面证据（非讲者原文）",
    }


def test_raw_pixels_reach_final_answer_and_visual_reference_survives_checkpoint():
    calls = []
    frame = receipt()

    def chat(messages, *_, **__):
        calls.append(messages)
        if len(calls) == 1:
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c",
                        "type": "function",
                        "function": {
                            "name": "read_video_frames",
                            "arguments": json.dumps({"asset_id": "v", "times_ms": [20000]}),
                        },
                    }
                ],
            }
        assert any(
            isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
            for m in messages
        )
        return {
            "role": "assistant",
            "content": json.dumps(
                {
                    "answer": "画面中可见设备。[1]",
                    "answer_type": "grounded",
                    "citations": [{"id": "f"}],
                    "questions": [],
                }
            ),
        }

    reader = SimpleNamespace(
        read=lambda *_: [frame],
        image_part=lambda _: {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}},
    )
    lease = SimpleNamespace(ensure=lambda: None, event=lambda *_: None)
    payload = {"owner": "alice", "course": "c", "sources": [{"id": "v", "name": "video", "kind": "VIDEO"}]}
    model = SimpleNamespace(chat=chat)
    graph = Agent(SimpleNamespace(), model, lease, payload, visual_reader=reader).build(InMemorySaver())
    config = {"configurable": {"thread_id": "visual"}}
    result = graph.invoke(
        {"question": "00:20画面里有什么设备", "mode": "ASK", "rounds": 0, "seen": {}, "result": {}}, config
    )
    assert result["result"]["citations"] == [frame]
    assert graph.get_state(config).values["visual_frames"]["f"] == frame
    assert len(calls) == 2


def test_visual_references_cannot_be_forged_as_transcribed_quotes():
    draft = {"answer": "x[1]", "citations": [{"frame_id": "outside"}]}
    with pytest.raises(ValueError, match="authorized frame"):
        validate_result(draft, {}, {"f": receipt()})
    with pytest.raises(ValueError, match="retrieved key"):
        validate_result({"answer": "x[1]", "citations": [{"key": "f", "quote": "anything"}]}, {})


@pytest.mark.parametrize(
    "asset,times", [("other", [0]), ("v", [-1]), ("v", [True]), ("v", [1, 1]), ("v", list(range(5)))]
)
def test_reader_rejects_invalid_scope_or_times_before_any_download(tmp_path, asset, times):
    storage = SimpleNamespace(download=lambda *_: pytest.fail("must not download"))
    reader = VisualReader(
        Settings(_env_file=None, data=tmp_path),
        storage,
        SimpleNamespace(),
        {"sources": [{"id": "v", "kind": "VIDEO"}]},
    )
    with pytest.raises(ValueError):
        reader.read(asset, times)


def test_cache_pixel_tampering_is_rejected_before_model_call(tmp_path):
    f = receipt()
    source = {"id": "v", "revision": 1, "content_hash": f["video_sha"]}
    reader = VisualReader(
        Settings(_env_file=None, data=tmp_path), None, None, {"owner": "alice", "sources": [source]}
    )
    from videoatlas.visual import POLICY

    identity = json.dumps(["alice", "v", 1, source["content_hash"], POLICY])
    path = tmp_path / "visual" / hashlib.sha256(identity.encode()).hexdigest() / "20000.jpg"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"different pixels")
    with pytest.raises(ValueError, match="pixels changed"):
        reader.image_part(f)


def test_cancelled_reader_does_not_touch_storage(tmp_path):
    from videoatlas.control import LeaseLost

    def ensure():
        raise LeaseLost("cancelled")

    reader = VisualReader(
        Settings(_env_file=None, data=tmp_path),
        None,
        SimpleNamespace(ensure=ensure),
        {
            "owner": "alice",
            "sources": [{"id": "v", "kind": "VIDEO", "revision": 1, "content_hash": "b" * 64}],
        },
    )
    with pytest.raises(LeaseLost):
        reader.read("v", [20000])


def test_requested_frame_and_total_budget_are_enforced_before_reader():
    reader = SimpleNamespace(read=lambda *_: pytest.fail("off-time frame must not be decoded"))
    agent = Agent(
        None,
        None,
        SimpleNamespace(ensure=lambda: None, event=lambda *_: None),
        {"owner": "alice", "course": "c", "sources": []},
        visual_reader=reader,
    )
    call = {
        "id": "bad",
        "function": {
            "name": "read_video_frames",
            "arguments": json.dumps({"asset_id": "v", "times_ms": [20000]}),
        },
    }
    result = agent.tools({"question": "仅查看00:12这一帧", "response": {"tool_calls": [call]}})
    assert "timestamp 12000" in result["cycle"][-1]["content"]
    call["function"]["arguments"] = json.dumps({"asset_id": "v", "times_ms": [12000]})
    result = agent.tools(
        {
            "question": "仅查看00:12这一帧",
            "response": {"tool_calls": [call]},
            "visual_frames": {str(i): receipt(str(i), i) for i in range(4)},
        }
    )
    assert "four original frames" in result["cycle"][-1]["content"]


def test_four_images_and_large_completed_tool_output_fit_real_provider_budget():
    import base64
    import io

    from PIL import Image

    from videoatlas.llm import bounded_context

    out = io.BytesIO()
    Image.new("RGB", (10, 10)).save(out, format="JPEG")
    part = {
        "type": "image_url",
        "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()},
    }

    def chat(messages, tools, **_):
        bounded_context(messages, tools)
        assert any(isinstance(m.get("content"), list) for m in messages)
        assert json.loads(messages[1]["content"])["retrieved"]
        return {}

    lease = SimpleNamespace(ensure=lambda: None, event=lambda *_: None)
    payload = {"owner": "alice", "course": "c", "sources": [{"id": "v", "name": "video", "kind": "VIDEO"}]}
    agent = Agent(
        SimpleNamespace(),
        SimpleNamespace(chat=chat),
        lease,
        payload,
        visual_reader=SimpleNamespace(image_part=lambda _: part),
    )
    rows = [
        {
            "id": str(i),
            "key": str(i),
            "asset_id": "v",
            "asset_name": "video",
            "text": "真正的原始片段" * 150,
            "source": "OCR",
            "start_ms": i * 1000,
        }
        for i in range(8)
    ]
    agent.reason(
        {
            "question": "根据画面回答",
            "mode": "ASK",
            "rounds": 2,
            "seen": {r["key"]: r for r in rows},
            "visual_frames": {str(i): receipt(str(i), i) for i in range(4)},
            "cycle": [{"role": "tool", "tool_call_id": "old", "content": "重复的已完成工具结果" * 1000}],
        }
    )

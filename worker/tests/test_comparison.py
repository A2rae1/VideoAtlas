import json
from types import SimpleNamespace

import pytest

from videoatlas.agent import Agent
from videoatlas.comparison import parse_plan

SOURCES = [
    {"id": "b", "name": "二号资料", "kind": "SUBTITLE", "revision": 1, "index_key": "new"},
    {"id": "a", "name": "一号资料", "kind": "VIDEO", "revision": 2, "index_key": "latest"},
]
PARTS = [{"source_id": "a", "question": "温度影响什么？"}, {"source_id": "b", "question": "光照影响什么？"}]


@pytest.mark.parametrize("identity", ["third", "a"])
def test_plan_rejects_an_unknown_or_repeated_source(identity):
    wrong = [PARTS[0], PARTS[1] | {"source_id": identity}]
    with pytest.raises(ValueError):
        parse_plan(json.dumps({"parts": wrong}), SOURCES)


def test_comparison_routes_explicit_subjects_to_their_published_sources():
    searches = []

    def search(owner, course, sources, query, limit):
        searches.append((owner, course, sources, query, limit))
        (source,) = sources
        return [{"key": source["id"], "asset_id": source["id"], "source": "OCR", "text": "原文"}]

    responses = [{"content": json.dumps({"parts": PARTS})}, {"content": "captured"}]
    prompts = []

    def chat(messages, *args, **kwargs):
        prompts.append(json.loads(messages[1]["content"]))
        return responses.pop(0)

    agent = Agent(
        SimpleNamespace(search=search),
        SimpleNamespace(chat=chat),
        SimpleNamespace(ensure=lambda: None, event=lambda *_: None),
        {"owner": "alice", "course": "course", "sources": SOURCES},
    )
    state = {"question": "比较一号资料的温度和二号资料的光照各自影响什么？", "mode": "ASK"}
    assert agent.comparison_request(state)
    assert not agent.comparison_request(state | {"question": "这两份资料给出记录吗？"})
    assert not agent.comparison_request(state | {"question": "比较两份资料的截图"})
    assert not agent.comparison_request(state | {"question": "比较其中一份资料里的温度和湿度"})
    assert not agent.comparison_request(state | {"question": "比较两份资料，温度和光照各自影响什么？"})
    assert agent.comparison_request(state | {"question": "视频中的温度和字幕里的照明各自影响什么？"})
    state.update(agent.prepare_comparison(state))
    assert searches == [
        ("alice", "course", [SOURCES[1]], "温度影响什么？", 4),
        ("alice", "course", [SOURCES[0]], "光照影响什么？", 4),
    ]
    agent.reason(state)
    assert prompts[-1]["comparison_parts"] == PARTS
    assert {hit["asset_id"] for hit in prompts[-1]["retrieved"]} == {"a", "b"}


def test_complete_comparison_requires_a_citation_from_each_requested_source():
    agent = Agent(None, None, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {})
    offered = {"a": {"asset_id": "a", "key": "a", "source": "ASR", "text": "温度会影响蒸发。"}}
    answer = {
        "answer": "温度会影响蒸发[1]。字幕没有足够证据。",
        "answer_type": "grounded",
        "citations": [{"key": "a", "quote": "温度会影响蒸发。"}],
    }
    state = {"mode": "ASK", "comparison": PARTS, "seen": offered}

    rejected = agent.verify(state | {"response": {"content": json.dumps(answer)}})
    assert "每份指定资料" in rejected["error"]

    answer["answer_type"] = "partial"
    accepted = agent.verify(state | {"response": {"content": json.dumps(answer)}})
    assert accepted["result"]["answer_type"] == "partial"

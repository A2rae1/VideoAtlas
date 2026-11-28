import json
from types import SimpleNamespace

import pytest

from videoatlas.agent import Agent, citation_excerpts, offered_excerpts, tool_evidence


def test_generated_ids_resolve_to_exact_ocr_without_copying_or_rewriting():
    row = {
        "key": "k",
        "asset_id": "v",
        "revision": 1,
        "asset_name": "视频",
        "text": "屏幕标题\n" * 60 + "先投小公司、再投一般意向公司，最后投最想去的公司。",
    }
    entries = citation_excerpts(row, "投递公司的顺序是什么？")
    selected = next(item for item in entries if "先投小公司" in item["text"])
    offers = offered_excerpts([{"key": row["key"], "excerpts": entries}])
    assert all(item["text"] in row["text"] and len(item["text"]) <= 120 for item in entries)
    agent = Agent(None, None, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {})
    result = agent.verify(
        {
            "response": {
                "content": json.dumps(
                    {"answer": "先从小公司投起[1]。", "citations": [{"id": selected["id"]}]}
                )
            },
            "seen": {"k": row},
            "citation_offers": offers,
        }
    )["result"]
    assert result["citations"][0]["quote"] == selected["text"]
    assert result["citations"][0]["key"] == "k"


def test_an_unoffered_excerpt_id_cannot_be_cited():
    events = []
    agent = Agent(
        None, None, SimpleNamespace(ensure=lambda: None, event=lambda *args: events.append(args)), {}
    )
    state = agent.verify(
        {
            "response": {"content": json.dumps({"answer": "内容[1]", "citations": [{"id": "foreign"}]})},
            "seen": {},
            "citation_offers": {},
            "rounds": 2,
        }
    )
    assert not state["result"] and "offered excerpt" in state["error"]
    assert events[0][0] == "warning" and events[0][1]["code"] == "ANSWER_VALIDATION"


def test_sixth_primary_result_keeps_its_neighbor_as_citable_evidence():
    rows = [
        {
            "key": str(i),
            "id": str(i),
            "asset_id": "v",
            "text": "普通句",
            "source": "ASR",
            "start_ms": i * 10000,
            "end_ms": i * 10000 + 1000,
        }
        for i in range(6)
    ]
    reason = dict(rows[-1], key="reason", id="reason", text="用数量对抗概率", start_ms=49000)
    repo = SimpleNamespace(timeline=lambda *args, **kwargs: [reason] if args[3] == 46000 else [])
    agent = Agent(repo, None, None, {"owner": "a", "course": "c", "sources": [{"id": "v"}]})
    hits = agent.with_neighbors(rows)
    output = tool_evidence(hits, "为什么要海投？", {"v": "VIDEO"})
    assert len(output) == 6
    assert any(
        item["key"] == "reason" and item["text"] == "用数量对抗概率" for item in output[-1]["excerpts"]
    )


def test_neighbor_window_reserves_both_sides_even_when_two_following_sentences_are_closer():
    hit = {
        "key": "conclusion",
        "id": "s",
        "asset_id": "v",
        "text": "一定要海投",
        "source": "ASR",
        "start_ms": 10000,
        "end_ms": 11000,
    }
    before = dict(hit, key="reason", text="用数量对抗概率", start_ms=5400, end_ms=10000)
    after = dict(hit, key="after", start_ms=11000, end_ms=12000)
    after_two = dict(hit, key="after_two", start_ms=12000, end_ms=13000)
    repo = SimpleNamespace(timeline=lambda *args, **kwargs: [before, hit, after, after_two])
    agent = Agent(repo, None, None, {"owner": "a", "course": "c", "sources": [{"id": "v"}]})
    assert [row["key"] for row in agent.with_neighbors([hit])[0]["_neighbors"]] == ["reason", "after"]


def test_partial_answer_gets_one_coverage_attempt_instead_of_silently_finalizing_a_gap():
    agent = Agent(None, None, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {})
    calls = []
    row = {"key": "k", "text": "部分事实", "asset_id": "v", "revision": 1}

    def expand(state):
        calls.append(state)
        return state["seen"] | {"extra": dict(row, key="extra")}, True

    agent.coverage_retry = expand
    state = {
        "question": "讲者经历是什么？",
        "mode": "ASK",
        "rounds": 2,
        "seen": {"k": row},
        "response": {
            "content": json.dumps(
                {
                    "answer_type": "partial",
                    "answer": "部分事实[1]，结果未找到。",
                    "citations": [{"key": "k", "quote": "部分事实"}],
                }
            )
        },
    }
    update = agent.recover(state | agent.verify(state))
    assert update["coverage_checked"] and not update["result"] and len(calls) == 1
    revised = state | update
    final = agent.recover(revised | agent.verify(revised))["result"]
    assert final["answer_type"] == "partial" and len(calls) == 1


@pytest.mark.parametrize("content", ["not JSON", '{"ids":["foreign"]}', "[]"])
def test_invalid_optional_selector_returns_the_original_abstention_without_a_retry(content):
    row = {"key": "k", "asset_id": "v", "id": "s", "text": "目录", "start_ms": 0, "source": "ASR"}
    calls = []
    repo = SimpleNamespace(scoped=lambda *_: [{"body": json.dumps(row)}], timeline=lambda *_, **__: [row])

    def chat(*args):
        calls.append(args)
        return {"content": content}

    agent = Agent(
        repo,
        SimpleNamespace(chat=chat),
        SimpleNamespace(ensure=lambda: None, event=lambda *_: None),
        {
            "owner": "a",
            "course": "c",
            "sources": [{"id": "v"}],
        },
    )
    state = {
        "question": "资料未讲的内容？",
        "mode": "ASK",
        "rounds": 2,
        "response": {
            "content": json.dumps({"answer_type": "insufficient", "answer": "资料未覆盖", "citations": []}),
        },
    }
    result = agent.recover(state | agent.verify(state))["result"]
    assert result["answer_type"] == "insufficient" and len(calls) == 1

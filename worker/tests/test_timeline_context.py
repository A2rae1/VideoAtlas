import json
from types import SimpleNamespace

import numpy as np

from videoatlas.agent import Agent, evidence_excerpt, tool_evidence
from videoatlas.config import Settings
from videoatlas.repository import Repository


def test_time_range_and_neighbor_context_use_only_the_published_source(tmp_path, monkeypatch):
    repo = Repository(Settings(_env_file=None, data=tmp_path))
    repo._embedding = SimpleNamespace(embed=lambda texts, **_: iter(np.array([1.0]) for _ in texts))
    monkeypatch.setattr(repo, "_publish_vectors", lambda _: None)
    source = {"id": "v", "name": "video", "revision": 1, "index_key": "published", "kind": "VIDEO"}
    spans = [
        {"id": "intro", "text": "准备了两个月", "start_ms": 40560, "end_ms": 42160, "source": "ASR"},
        {"id": "result", "text": "获得多份录用意向", "start_ms": 42160, "end_ms": 43560, "source": "ASR"},
        {"id": "ocr", "text": "画面内容", "start_ms": 40000, "end_ms": 45000, "source": "OCR"},
    ]
    repo.index("alice", "course", source, spans)
    repo.index("alice", "course", source | {"index_key": "unpublished"}, [spans[0] | {"text": "另一个代次"}])
    repo.index("bob", "course", source, [spans[0] | {"text": "他人的资料"}])

    calls = []
    model = SimpleNamespace(chat=lambda messages, *_, **kwargs: calls.append((messages, kwargs)) or {})
    lease = SimpleNamespace(ensure=lambda: None, event=lambda *_: None)
    agent = Agent(repo, model, lease, {"owner": "alice", "course": "course", "sources": [source]})
    state = agent.reason({"question": "只根据00:34–00:51的语音，讲者说了什么？", "mode": "ASK"})
    assert {row["id"] for row in state["seen"].values()} == {"intro", "result"}
    context = json.loads(calls[0][0][1]["content"])
    assert context["requested_time_ms"] == [34000, 51000]
    assert context["source_coverage"]["assets"][0]["channels"] == {"ASR": 2, "OCR": 1}
    assert not calls[0][1]["force_tools"]
    first = next(row for row in state["seen"].values() if row["id"] == "intro")
    expanded = agent.with_neighbors([first])
    assert [row["id"] for row in expanded] == ["intro"]
    assert [row["id"] for row in expanded[0]["_neighbors"]] == ["result"]


def test_long_slide_excerpt_can_include_relevant_text_beyond_first_220_characters():
    text = "无关目录\n" * 110 + "校园网不稳定时，可以使用分片上传与断点续传。"
    excerpt = evidence_excerpt(text, "为什么需要分片上传和断点续传？")
    assert "校园网不稳定" in excerpt
    assert excerpt in text and len(excerpt) <= 340


def test_tool_output_preserves_type_under_a_byte_budget():
    hits = [
        {"key": str(i), "asset_id": "v", "text": "画面里的课程内容" * 60, "source": "OCR"} for i in range(8)
    ]
    response = tool_evidence(hits, "课程内容", {"v": "VIDEO"})
    assert 0 < len(response) < len(hits)
    assert all(item["asset_kind"] == "VIDEO" and item["source"] == "OCR" for item in response)
    assert len(json.dumps(response, ensure_ascii=False).encode()) <= 6000


def test_coverage_selector_keeps_a_two_sentence_fact_instead_of_keyword_only_matches():
    rows = [
        {
            "id": str(i),
            "key": str(i),
            "asset_id": "v",
            "text": "通用的准备建议",
            "start_ms": i * 1000,
            "end_ms": (i + 1) * 1000,
            "source": "ASR",
        }
        for i in range(32)
    ]
    rows[16]["text"], rows[17]["text"] = "我用了两个月", "获得多份实习意向"
    repo = SimpleNamespace(
        scoped=lambda *_: [{"body": json.dumps(row)} for row in rows], timeline=lambda *_, **__: rows
    )
    calls = []

    def select(messages):
        evidence = json.loads(messages[1]["content"])["evidence"]
        calls.append(evidence)
        return {
            "content": json.dumps(
                {
                    "ids": [
                        item["id"]
                        for item in evidence
                        if rows[16]["text"] in item["text"] or rows[17]["text"] in item["text"]
                    ]
                }
            )
        }

    agent = Agent(
        repo,
        SimpleNamespace(chat=select),
        SimpleNamespace(event=lambda *_: None),
        {"owner": "a", "course": "c", "sources": [{"id": "v"}]},
    )
    seen, expanded = agent.coverage_retry({"question": "讲者自己的经历是什么？", "seen": {}})
    assert expanded and {"16", "17"} <= {row["id"] for row in seen.values()}
    assert len(seen) <= 12
    assert len(calls) == 1

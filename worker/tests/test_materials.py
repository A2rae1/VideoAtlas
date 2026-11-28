import json
from types import SimpleNamespace

import pytest

from videoatlas.agent import Agent, validate_result
from videoatlas.summarize import batches, chapter_result, compose, map_evidence, prepare


def span(index, text):
    return {
        "id": str(index),
        "key": str(index),
        "asset_id": "v",
        "asset_name": "lesson",
        "revision": 1,
        "start_ms": index * 1000,
        "text": text,
    }


def test_long_content_batches_cover_all_distinct_source_text():
    rows = [span(i, str(i) + "片段内容" * 500) for i in range(12)]
    rows.append(dict(rows[2], key="duplicate"))
    chunks = list(batches(rows))
    assert len(chunks) > 1
    for original in rows[:12]:
        rebuilt = "".join(
            part["text"] for chunk in chunks for part in chunk if part["key"] == original["key"]
        )
        assert rebuilt == original["text"]
    assert not any(part["key"] == "duplicate" for chunk in chunks for part in chunk)
    assert all(sum(len(part["text"]) for part in chunk) <= 3600 for chunk in chunks)


def test_map_points_get_program_generated_source_numbers():
    evidence = span(0, "更新数据库以后删除缓存")
    result = chapter_result(
        {
            "points": [
                {"text": "先更新数据库", "key": "0", "quote": "更新数据库"},
                {"text": "再删除缓存", "key": "0", "quote": "删除缓存"},
            ]
        },
        {"0": evidence},
    )
    assert result["answer"] == "- 先更新数据库 [1]\n- 再删除缓存 [2]"
    assert [c["quote"] for c in result["citations"]] == ["更新数据库", "删除缓存"]


def test_map_point_bad_quotes_and_preexisting_reference_numbers_are_rejected():
    evidence = span(0, "先更新数据库")
    with pytest.raises(ValueError):
        chapter_result({"points": [{"text": "事实", "key": "0", "quote": "先删除缓存"}]}, {"0": evidence})
    with pytest.raises(ValueError):
        chapter_result({"points": [{"text": "事实[8]", "key": "0", "quote": "更新数据库"}]}, {"0": evidence})


def test_irrelevant_map_batch_can_abstain_without_invented_sources():
    result = chapter_result({"points": [], "questions": []}, {})
    assert result["answer_type"] == "insufficient"
    assert not result["citations"]


def test_ocr_original_quote_is_bound_by_program_without_model_retyping():
    evidence = span(0, "校园网不稳定，采用断点续\n<\n传避免重复上传")
    choices, mapping = map_evidence([evidence], {"v": "VIDEO"})
    assert choices[0]["id"] == "e0"
    result = chapter_result(
        {"points": [{"text": "断点续传用于网络中断恢复", "evidence_id": "e0"}]}, {"0": evidence}, mapping
    )
    assert result["citations"][0]["quote"] == evidence["text"]
    with pytest.raises(ValueError):
        chapter_result({"points": [{"text": "事实", "evidence_id": "invented"}]}, {"0": evidence}, mapping)


def test_notes_can_cite_two_sources_for_a_claim_about_an_ordered_sequence():
    a, b = span(0, "第一步更新数据库。"), span(1, "第二步删除缓存。")
    _, mapping = map_evidence([a, b], {"v": "VIDEO"})
    result = chapter_result(
        {"points": [{"text": "先更新数据库，再删除缓存", "evidence_ids": ["e0", "e1"]}]},
        {"0": a, "1": b},
        mapping,
    )
    assert result["answer"] == "- 先更新数据库，再删除缓存 [1][2]"
    assert [citation["quote"] for citation in result["citations"]] == [a["text"], b["text"]]


def test_overview_reindexes_each_chapters_local_sources_without_new_claims():
    a, b, c = span(0, "原文甲"), span(1, "原文乙"), span(2, "原文丙")
    chapters = [
        {
            "title": "甲段",
            "answer": "- 要点乙 [2]",
            "citations": [{"key": "0", "quote": "原文甲"}, {"key": "1", "quote": "原文乙"}],
            "questions": [],
        },
        {
            "title": "乙段",
            "answer": "- 要点丙 [1]",
            "citations": [{"key": "2", "quote": "原文丙"}],
            "questions": [],
        },
    ]
    repo = SimpleNamespace(scoped=lambda *args: [{"body": json.dumps(s), "key": s["key"]} for s in [a, b, c]])
    result = compose(chapters, repo, {"owner": "a", "course": "c", "sources": [{"id": "v", "revision": 1}]})
    assert "要点乙 [1]" in result["answer"]
    assert "要点丙 [2]" in result["answer"]
    assert [citation["quote"] for citation in result["citations"]] == ["原文乙", "原文丙"]


def test_completed_map_batches_are_reused_without_model_calls(tmp_path):
    evidence = span(0, "缓存未命中时读取数据库")
    repo = SimpleNamespace(scoped=lambda *args: [{"body": json.dumps(evidence)}])
    count = []

    def chat(messages):
        count.append(1)
        return {
            "content": json.dumps({"points": [{"text": "缓存读取", "evidence_id": "e0"}], "questions": []})
        }

    model = SimpleNamespace(chat=chat, settings=SimpleNamespace(deepseek_model="fake-test-only"))
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *args: None)
    payload = {"owner": "a", "course": "c", "sources": [{"id": "v", "revision": 1}], "question": "学习缓存"}
    first, coverage = prepare(repo, model, lease, payload, tmp_path)
    second, _ = prepare(repo, model, lease, payload, tmp_path)
    assert len(count) == 1
    assert first == second
    assert coverage["batches_completed"] == coverage["batches_total"] == 1
    prepare(repo, model, lease, payload | {"question": "更换目标"}, tmp_path)
    assert len(count) == 2
    model.settings.llm_profile = "thinking-high-8k"
    prepare(repo, model, lease, payload, tmp_path)
    assert len(count) == 3
    model.settings.llm_profile = "standard"
    prepare(repo, model, lease, payload, tmp_path)
    assert len(count) == 3


def test_invalid_ids_do_not_discard_valid_points_or_cache_a_partial_batch(tmp_path):
    sample = span(0, "缓存未命中时读取数据库")
    repo = SimpleNamespace(scoped=lambda *args: [{"body": json.dumps(sample)}])
    response = {
        "points": [
            {"text": "缓存未命中时读取数据库", "evidence_ids": ["e0"]},
            {"text": "缺少依据", "evidence_ids": ["invented"]},
        ]
    }
    model = SimpleNamespace(
        chat=lambda *_: {"content": json.dumps(response)}, settings=SimpleNamespace(deepseek_model="test")
    )
    warnings = []
    lease = SimpleNamespace(
        ensure=lambda: None, progress=lambda *_: None, event=lambda _, body: warnings.append(body)
    )
    payload = {"owner": "a", "course": "c", "sources": [{"id": "v", "revision": 1}], "question": "学习缓存"}
    chapters, coverage = prepare(repo, model, lease, payload, tmp_path)
    assert "缺少依据" not in chapters[0]["answer"]
    assert chapters[0]["citations"][0]["quote"] == sample["text"]
    assert coverage["partial_batches"] == 1
    assert warnings[-1]["code"] == "CHAPTER_PARTIAL"
    assert not list(tmp_path.glob("*.json"))


def test_bad_question_schema_is_rejected():
    with pytest.raises(ValueError):
        validate_result({"answer": "资料未覆盖", "answer_type": "insufficient", "questions": "invented"}, {})


def test_agent_stops_tool_loop_and_requests_final_output():
    calls = []
    model = SimpleNamespace(chat=lambda *args, **kwargs: calls.append(kwargs) or {"content": "{}"})
    agent = Agent(None, model, SimpleNamespace(ensure=lambda: None), {})
    agent.reason({"rounds": 3, "question": "为什么", "mode": "ASK", "seen": {"k": span(0, "证据")}})
    assert calls[0]["finalize"] is True

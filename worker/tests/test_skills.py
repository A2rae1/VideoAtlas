import json
from types import SimpleNamespace

import pytest

from videoatlas.skill_router import catalog, instructions, route
from videoatlas.summarize import prepare


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("ASK", "explain"),
        ("GRADE", "explain"),
        ("NOTES", "notes"),
        ("OUTLINE", "outline"),
        ("QUIZ", "quiz"),
        ("REVIEW", "review"),
    ],
)
def test_modes_route_to_their_execution_and_output_packages(mode, expected):
    skill = route(mode)
    assert skill.id == expected
    assert ("map_all_sources" in skill.steps) == (mode in {"NOTES", "OUTLINE", "QUIZ", "REVIEW"})


def test_history_tool_is_only_exposed_when_the_conversation_has_history():
    assert "read_recent_messages" not in route("ASK", False).tools
    assert "read_recent_messages" in route("ASK", True).tools
    assert "read_recent_messages" not in route("QUIZ", True).tools
    assert all("shell" not in pack.tools for pack in catalog())


def test_output_contract_is_enforced_not_only_described_in_a_prompt():
    with pytest.raises(ValueError):
        route("QUIZ").validate({"questions": []})
    with pytest.raises(ValueError):
        route("NOTES").validate({"questions": [{"question": "x", "answer": "y"}]})
    assert route("QUIZ").validate({"questions": [{"question": "x", "answer": "y"}] * 2})


def test_only_selected_skill_instructions_are_loaded_by_default():
    skill = route("ASK")
    assert len(instructions(skill, "routed").encode()) < len(instructions(skill, "all").encode())
    with pytest.raises(ValueError):
        instructions(skill, "unknown")


def test_invalid_quiz_map_result_is_never_cached_as_a_completed_batch(tmp_path):
    evidence = {
        "key": "k",
        "id": "s1",
        "asset_id": "v",
        "asset_name": "lesson",
        "revision": 1,
        "start_ms": 0,
        "text": "缓存未命中则查询数据库",
    }
    repo = SimpleNamespace(scoped=lambda *args: [{"body": json.dumps(evidence)}])
    model = SimpleNamespace(
        settings=SimpleNamespace(deepseek_model="fake-test-only"),
        chat=lambda *args: {
            "content": json.dumps(
                {
                    "answer": "读取数据库[1]",
                    "citations": [{"key": "k", "quote": "查询数据库"}],
                    "questions": [],
                }
            )
        },
    )
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *args: None, event=lambda *args: None)
    with pytest.raises(ValueError, match="CHAPTER_VALIDATION_FAILED"):
        prepare(
            repo,
            model,
            lease,
            {
                "owner": "a",
                "course": "c",
                "sources": [{"id": "v", "revision": 1}],
                "mode": "QUIZ",
                "question": "生成自测",
            },
            tmp_path,
        )
    assert not list(tmp_path.glob("*.json"))

import json
from types import SimpleNamespace

from videoatlas.agent import Agent, adjacent_evidence_groups, citation_excerpts, offered_excerpts


def test_adjacent_group_expands_to_original_citations_and_preserves_code():
    rows = [
        dict(
            key="a",
            id="a",
            asset_id="v",
            revision=1,
            source="ASR",
            text="测量用于了解水的",
            start_ms=0,
            end_ms=1200,
        ),
        dict(
            key="b",
            id="b",
            asset_id="v",
            revision=1,
            source="ASR",
            text="可用量和分布。",
            start_ms=1200,
            end_ms=2000,
        ),
        dict(
            key="c",
            id="c",
            asset_id="c",
            revision=1,
            source="ASR",
            text="另一资料。",
            start_ms=2000,
            end_ms=3000,
        ),
    ]
    seen = {row["key"]: row for row in rows}
    entries = [{"key": row["key"], "excerpts": citation_excerpts(row, "测量作用")} for row in rows]
    (group,) = adjacent_evidence_groups(entries, seen, {})
    assert [item["key"] for item in group["excerpts"]] == ["a", "b"]
    offers = offered_excerpts(entries, [group])
    draft = {
        "answer": "理解水的可用量和分布[1]。另一份材料说的是别的事[2]。代码 `x[0]`。",
        "citations": [{"id": group["id"]}, {"id": entries[-1]["excerpts"][0]["id"]}],
    }
    agent = Agent(None, None, SimpleNamespace(ensure=lambda: None, event=lambda *_: None), {})
    state = {"mode": "ASK", "seen": seen, "citation_offers": offers}
    result = agent.verify(state | {"response": {"content": json.dumps(draft)}})["result"]
    assert result["answer"] == "理解水的可用量和分布[1][2]。另一份材料说的是别的事[3]。代码 `x[0]`。"
    assert [(c["span_id"], c["start_ms"]) for c in result["citations"]] == [
        ("a", 0),
        ("b", 1200),
        ("c", 2000),
    ]

    draft["citations"] = [{"parts": [{"key": "a", "quote": "测量用于了解水的"}]}]
    assert not agent.verify(state | {"response": {"content": json.dumps(draft)}})["result"]

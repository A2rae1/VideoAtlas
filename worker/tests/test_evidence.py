import json
from types import SimpleNamespace

import numpy as np
import pytest

from videoatlas.agent import Agent, validate_result
from videoatlas.config import Settings
from videoatlas.control import Lease, LeaseLost
from videoatlas.media import subtitle_spans
from videoatlas.repository import Repository
from videoatlas.storage import Storage


@pytest.fixture
def repo(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data=tmp_path)
    repository = Repository(settings)
    # Deterministic fake embeddings test authorization/ranking plumbing only.
    repository._embedding = SimpleNamespace(
        embed=lambda texts, **kwargs: iter([np.array([1.0, 0.0]) for _ in texts])
    )
    monkeypatch.setattr(repository, "embed", lambda text: [1.0, 0.0])
    monkeypatch.setattr(repository, "_publish_vectors", lambda rows: None)
    monkeypatch.setattr(repository, "remote_scores", lambda *args: {})
    return repository


def insert(repo, owner, course, asset, revision, text):
    repo.index(
        owner,
        course,
        {"id": asset, "name": asset, "revision": revision},
        [{"id": "s1", "text": text, "start_ms": 0, "end_ms": 3000, "source": "SUBTITLE"}],
    )


def test_search_and_read_never_cross_owner_course_revision(repo):
    insert(repo, "alice", "course", "a", 1, "缓存旧版本")
    insert(repo, "alice", "course", "a", 2, "更新数据库以后删除缓存")
    insert(repo, "bob", "course", "b", 1, "秘密缓存")
    insert(repo, "alice", "other", "c", 1, "其他课程缓存")
    sources = [{"id": "a", "revision": 2}]
    results = repo.search("alice", "course", sources, "缓存")
    assert len(results) == 1
    assert results[0]["text"] == "更新数据库以后删除缓存"
    secret = json.loads(repo.scoped("bob", "course", [{"id": "b", "revision": 1}])[0]["body"])
    with pytest.raises(ValueError):
        repo.read("alice", "course", sources, [secret["key"]])
    assert repo.search("alice", "course", [], "缓存") == []


def test_fts_user_query_cannot_inject_sql_or_scope(repo):
    insert(repo, "a", "c", "v", 1, "数据库索引")
    assert isinstance(repo.search("a", "c", [{"id": "v", "revision": 1}], '" OR 1=1 --'), list)
    assert repo.scoped("a", "c' OR 1=1 --", [{"id": "v", "revision": 1}]) == []


def test_coverage_counts_only_selected_published_owner_course_and_revision(repo):
    def publish(owner, course, revision, namespace, channel):
        repo.index(
            owner,
            course,
            {"id": "v", "name": "video", "revision": revision, "index_key": namespace},
            [
                {"id": channel, "text": "已提取内容", "source": channel},
            ],
        )

    publish("alice", "c", 1, "old", "SUBTITLE")
    publish("alice", "c", 2, "current", "ASR")
    # Same namespace publication is replacement, so publish both current channels together.
    repo.index(
        "alice",
        "c",
        {"id": "v", "name": "video", "revision": 2, "index_key": "current"},
        [
            {"id": "asr", "text": "讲者的声音", "source": "ASR"},
            {"id": "ocr", "text": "画面文字", "source": "OCR"},
        ],
    )
    publish("alice", "c", 2, "unpublished", "SUBTITLE")
    publish("bob", "c", 2, "current", "SUBTITLE")
    insert(repo, "alice", "other", "other-asset", 2, "其他课程的内容")
    sources = [{"id": "v", "revision": 2, "index_key": "current"}]
    actual = repo.coverage("alice", "c", sources)
    assert actual["assets"] == [
        {"asset_id": "v", "revision": 2, "channels": {"ASR": 1, "OCR": 1}, "indexed_spans": 2}
    ]
    assert not actual["truncated"]
    assert repo.coverage("alice", "c", [])["assets"] == []
    assert repo.coverage("alice", "c", [{"id": "v", "revision": 2}])["assets"] == []


def test_late_generation_cannot_change_published_namespace(repo):
    def publish(namespace, text):
        repo.index(
            "a",
            "c",
            {"id": "v", "name": "v", "revision": 2, "index_key": namespace},
            [{"id": "s1", "text": text}],
        )

    publish("current", "正确的缓存结论")
    publish("fenced", "已过期的缓存结论")
    sources = [{"id": "v", "revision": 2, "index_key": "current"}]
    assert [r["text"] for r in repo.search("a", "c", sources, "缓存")] == ["正确的缓存结论"]
    stale = json.loads(repo.scoped("a", "c", [{"id": "v", "revision": 2, "index_key": "fenced"}])[0]["body"])
    with pytest.raises(ValueError):
        repo.read("a", "c", sources, [stale["key"]])
    assert repo.scoped("a", "c", [{"id": "v", "revision": 2}]) == []


def test_partial_remote_index_never_gets_completion_marker(repo, monkeypatch):
    import httpx

    def interrupted(rows):
        raise httpx.ReadTimeout("interrupted after partial upload")

    monkeypatch.setattr(repo, "_publish_vectors", interrupted)
    insert(repo, "a", "c", "v", 1, "缓存故障回退")
    sources = [{"id": "v", "revision": 1}]
    assert not repo.remote_ready("qdrant", "a", sources)
    assert repo.search("a", "c", sources, "缓存")[0]["text"] == "缓存故障回退"
    with pytest.raises(ValueError, match="EMBEDDING_REINDEX_REQUIRED"):
        repo.scoped("a", "c", [dict(sources[0], embedding_model="changed-model")])


def test_scoped_lexical_topk_is_not_crowded_out_by_other_owners(repo):
    for i in range(140):
        insert(repo, "stranger", "c", str(i), 1, "缓存 缓存 缓存")
    insert(repo, "a", "c", "v", 1, "我的缓存")
    assert repo.search("a", "c", [{"id": "v", "revision": 1}], "缓存")[0]["text"] == "我的缓存"


def test_exact_term_ranking_contributes_its_rank_not_a_boolean_bonus(repo, monkeypatch):
    docs = [{"id": str(i), "text": "通知消息" + " background" * 25} for i in range(12)]
    docs.append({"id": "exact", "text": "RETRY_ORDER_713 appears when the order timeout is reached"})
    source = {"id": "v", "name": "lesson", "revision": 1}
    repo.index("a", "c", source, docs)
    with repo.connect() as db:
        db.execute("UPDATE span SET vector='[0.8,0.6]' WHERE span_id='exact'")
    found = repo.search("a", "c", [source], "RETRY_ORDER_713", 6)
    assert found[0]["id"] == "exact"


def test_subtitles_preserve_timestamps_and_drop_invalid(tmp_path):
    path = tmp_path / "sample.vtt"
    path.write_text(
        "WEBVTT\n\n00:01.000 --> 00:03.500\n<b>缓存命中</b>\n\n00:04.000 --> 00:02.000\n非法\n",
        encoding="utf-8",
    )
    spans = subtitle_spans(path)
    assert spans == [
        {"id": "s00000", "text": "缓存命中", "start_ms": 1000, "end_ms": 3500, "source": "SUBTITLE"}
    ]


def test_empty_subtitle_is_not_success(tmp_path):
    path = tmp_path / "empty.srt"
    path.write_text("not a subtitle", encoding="utf-8")
    with pytest.raises(ValueError):
        subtitle_spans(path)


def test_citation_must_be_exact_and_retrieved():
    seen = {"k": {"key": "k", "text": "先更新数据库，再删除缓存", "asset_name": "课件", "revision": 2}}
    with pytest.raises(ValueError):
        validate_result({"answer": "回答", "citations": [{"key": "other", "quote": "先更新数据库"}]}, seen)
    with pytest.raises(ValueError):
        validate_result({"answer": "回答", "citations": [{"key": "k", "quote": "先删除缓存"}]}, seen)
    result = validate_result(
        {"answer": "回答[1]", "citations": [{"key": "k", "quote": "先更新数据库"}]}, seen
    )
    assert result["citations"][0]["revision"] == 2
    assert "版本2" in result["markdown"]


def test_grounded_requires_citation_but_insufficient_can_abstain():
    with pytest.raises(ValueError):
        validate_result({"answer": "编造结论", "citations": []}, {})
    assert validate_result({"answer": "资料未覆盖", "answer_type": "insufficient"}, {})["citations"] == []


@pytest.mark.parametrize("marker", ["[0]", "[2]", "[6]"])
def test_out_of_range_source_number_is_rejected(marker):
    evidence = {"k": {"key": "k", "text": "正确原文", "asset_id": "v", "revision": 1}}
    with pytest.raises(ValueError, match="Source marker"):
        validate_result(
            {"answer": "结论" + marker, "citations": [{"key": "k", "quote": "正确原文"}]}, evidence
        )


@pytest.mark.parametrize("code", ["`items[0]`", "```python\nitems[99]\n```"])
def test_literal_code_brackets_are_not_treated_as_source_numbers(code):
    assert (
        validate_result({"answer": code + " 的含义资料未给出", "answer_type": "insufficient"}, {})[
            "citations"
        ]
        == []
    )


@pytest.mark.parametrize("body", ["更新流程见附录。", "更新数据库[1]，编号`[2]`是代码。"])
def test_citations_must_be_linked_from_prose(body):
    seen = {"k": {"key": "k", "text": "更新数据库，再删除缓存"}}
    with pytest.raises(ValueError, match="Every citation"):
        validate_result(
            {
                "answer": body,
                "citations": [
                    {"key": "k", "quote": "更新数据库"},
                    {"key": "k", "quote": "删除缓存"},
                ],
            },
            seen,
        )


def test_lease_loss_stops_side_effects():
    lease = Lease(None, {"generation": 2}, "w")
    lease.lost.set()
    with pytest.raises(LeaseLost):
        lease.ensure()


def test_storage_scope_checked_before_any_io(tmp_path):
    settings = Settings(_env_file=None, data=tmp_path, storage="local")
    storage = Storage(settings)
    with pytest.raises(ValueError):
        storage.download("owner", {"id": "asset", "object_key": "other/asset/source"}, tmp_path / "out")


def test_tool_errors_do_not_execute_another_tool(repo):
    events = []
    agent = Agent(
        repo,
        None,
        SimpleNamespace(ensure=lambda: None, event=lambda *args: events.append(args)),
        {"owner": "a", "course": "c", "sources": []},
    )
    result = agent.tools(
        {
            "seen": {},
            "response": {
                "role": "assistant",
                "tool_calls": [{"id": "one", "function": {"name": "delete_everything", "arguments": "{}"}}],
            },
        }
    )
    assert "Unknown tool" in result["cycle"][1]["content"]
    assert result["seen"] == {}

from unittest.mock import Mock

import pytest

from videoatlas.agent import direct_transcript

PAYLOAD = {
    "owner": "u",
    "course": "c",
    "sources": [{"id": "a", "revision": 2}],
    "question": "第65秒的字幕原文是什么？",
}
ROW = {
    "asset_id": "a",
    "revision": 2,
    "asset_name": "课程",
    "key": "k",
    "id": "s1",
    "text": "先写入数据库。",
    "source": "SUBTITLE",
    "start_ms": 65000,
    "end_ms": 67000,
}


@pytest.mark.parametrize("question,kind", [(PAYLOAD["question"], "SUBTITLE"), ("01:05处的转写内容", "ASR")])
def test_literal_question(question, kind):
    repo = Mock()
    repo.timeline.return_value = [ROW | {"source": kind}]
    result = direct_transcript(repo, PAYLOAD | {"question": question})
    repo.timeline.assert_called_once_with("u", "c", PAYLOAD["sources"], 65000, 65001, source=kind, limit=2)
    assert result["citations"][0]["quote"] == ROW["text"]
    assert result["citations"][0]["span_id"] == "s1"
    assert ROW["text"] in result["markdown"]


@pytest.mark.parametrize(
    "change",
    [
        {"history": [{}]},
        {"mode": "SUMMARY"},
        {"sources": [{}, {}]},
        {"question": "01:65字幕"},
        {"question": "第65秒的字幕是什么意思？"},
        {"question": "第65秒的字幕和画面"},
    ],
)
def test_other_intents_do_not_read(change):
    repo = Mock()
    assert direct_transcript(repo, PAYLOAD | change) is None
    repo.timeline.assert_not_called()


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [ROW, ROW],
        [ROW | {"revision": 1}],
        [ROW | {"asset_id": "b"}],
        [ROW | {"text": "字" * 121}],
        [ROW | {"text": "看[3]"}],
        [ROW | {"end_ms": 65000}],
        [ROW | {"source": "OCR"}],
    ],
)
def test_uncertain_evidence_falls_back(rows):
    repo = Mock()
    repo.timeline.return_value = rows
    assert direct_transcript(repo, PAYLOAD) is None

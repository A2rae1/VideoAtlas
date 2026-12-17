from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from videoatlas.repository import Repository


def test_query_identity_and_scope(tmp_path):
    repo = Repository(SimpleNamespace(data=tmp_path, elasticsearch_url="", embedding_identity="v1"))
    repo.embed = Mock(side_effect=lambda _: [1.0])
    repo.query_vector("a", "x")[0] = 0
    assert repo.query_vector("a", "x") == [1.0]
    assert repo.embed.call_count == 1
    repo.query_vector("a", "X")
    repo.query_vector("b", "x")
    repo.settings.embedding_identity = "v2"
    repo.query_vector("a", "x")
    assert repo.embed.call_count == 4
    assert repo.search("a", "c", [{"id": "missing", "revision": 1}], "x") == []
    assert repo.embed.call_count == 4


def test_query_failure_and_eviction(tmp_path):
    repo = Repository(SimpleNamespace(data=tmp_path, elasticsearch_url="", embedding_identity="v1"))
    repo.embed = Mock(side_effect=[RuntimeError(), [float("nan")], [2.0]])
    with pytest.raises(RuntimeError):
        repo.query_vector("a", "x")
    repo.query_vector("a", "x")
    assert repo.query_vector("a", "x") == [2.0]
    repo.embed = Mock(return_value=[3.0])
    for i in range(128):
        repo.query_vector("a", str(i))
    assert len(repo._queries) == 128
    assert repo.query_vector("a", "x") == [3.0]

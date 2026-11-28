import json

import httpx
import pytest

from videoatlas.elastic import ElasticIndex, rrf


def test_rrf_deduplicates_within_each_ranking_and_is_stable():
    assert rrf(["a", "a", "b"], ["b", "a"]) == ["a", "b"]
    assert rrf([], []) == []


def test_both_elastic_paths_filter_before_topk():
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"hits": {"hits": [{"_id": "only-allowed"}]}})

    client = httpx.Client(base_url="http://test", transport=httpx.MockTransport(handle))
    index = ElasticIndex("http://test", "model", client)
    result = index.rankings(
        "alice", "course", [{"id": "v", "revision": 3, "index_key": "published"}], ["缓存"], [1.0, 0.0]
    )
    assert result["rrf"] == ["only-allowed"]
    for body in requests:
        scope = body["knn"]["filter"] if "knn" in body else body["query"]["bool"]["filter"][0]
        assert {"term": {"owner": "alice"}} in scope["bool"]["filter"]
        assert {"term": {"course": "course"}} in scope["bool"]["filter"]
        assert '"index_key": "published"' in json.dumps(scope)
        assert '"revision": 3' in json.dumps(scope)
    assert index.rankings("alice", "course", [], [], []) == {"bm25": [], "vector": [], "rrf": []}
    assert len(requests) == 2


def test_elastic_partial_bulk_is_not_a_success():
    def handle(request):
        return httpx.Response(200, json={"errors": True, "items": [{"index": {"status": 429}}]})

    client = httpx.Client(base_url="http://test", transport=httpx.MockTransport(handle))
    index = ElasticIndex("http://test", "model", client)
    with pytest.raises(ValueError, match="ELASTIC_PARTIAL_PUBLICATION"):
        index.publish([("k", "o", "c", "a", 1, "s", '{"text":"缓存"}', "[1,0]", "ns")], lambda text: [text])

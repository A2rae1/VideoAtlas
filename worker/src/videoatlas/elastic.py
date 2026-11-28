"""Optional scoped BM25 + kNN, fused in the application with reciprocal ranks."""

import hashlib
import json
import time

import httpx


def rrf(*rankings, constant=60):
    scores = {}
    for ranking in rankings:
        for rank, key in enumerate(dict.fromkeys(ranking), 1):
            scores[key] = scores.get(key, 0.0) + 1 / (constant + rank)
    return sorted(scores, key=lambda key: (-scores[key], key))


def scope(owner, course, sources):
    return {
        "bool": {
            "filter": [
                {"term": {"owner": owner}},
                {"term": {"course": course}},
                {
                    "bool": {
                        "minimum_should_match": 1,
                        "should": [
                            {
                                "bool": {
                                    "filter": [
                                        {"term": {"asset": s["id"]}},
                                        {"term": {"revision": s["revision"]}},
                                        {"term": {"index_key": s.get("index_key", "")}},
                                    ]
                                }
                            }
                            for s in sources
                        ],
                    }
                },
            ]
        }
    }


class ElasticIndex:
    def __init__(self, url, model, client=None):
        self.index = "videoatlas_" + hashlib.sha256(model.encode()).hexdigest()[:12]
        self.client = client or httpx.Client(base_url=url, timeout=10)

    def request(self, method, path, **kwargs):
        response = self.client.request(method, "/" + self.index + path, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else {}

    def publish(self, rows, tokenize):
        if not rows:
            return
        exists = self.client.head("/" + self.index)
        if exists.status_code == 404:
            fields = {key: {"type": "keyword"} for key in ["owner", "course", "asset", "index_key"]}
            fields |= {
                "revision": {"type": "integer"},
                "tokens": {"type": "text", "analyzer": "whitespace"},
                "vector": {
                    "type": "dense_vector",
                    "dims": len(json.loads(rows[0][7])),
                    "index": True,
                    "similarity": "cosine",
                },
            }
            response = self.client.put(
                "/" + self.index,
                json={
                    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                    "mappings": {"dynamic": "strict", "properties": fields},
                },
            )
            if (
                response.status_code != 400
                or response.json().get("error", {}).get("type") != "resource_already_exists_exception"
            ):
                response.raise_for_status()
        else:
            exists.raise_for_status()
        for offset in range(0, len(rows), 64):
            batch = rows[offset : offset + 64]
            lines = []
            for row in batch:
                lines += [
                    json.dumps({"index": {"_id": row[0]}}),
                    json.dumps(
                        {
                            "owner": row[1],
                            "course": row[2],
                            "asset": row[3],
                            "revision": row[4],
                            "index_key": row[8],
                            "tokens": " ".join(tokenize(json.loads(row[6])["text"])),
                            "vector": json.loads(row[7]),
                        },
                        ensure_ascii=False,
                    ),
                ]
            result = self.request(
                "POST",
                "/_bulk?refresh=wait_for",
                content="\n".join(lines) + "\n",
                headers={"Content-Type": "application/x-ndjson"},
            )
            if result.get("errors") or len(result.get("items", [])) != len(batch):
                raise ValueError("ELASTIC_PARTIAL_PUBLICATION")

    def rankings(self, owner, course, sources, query_terms, vector, limit=48):
        if not sources:
            return {"bm25": [], "vector": [], "rrf": []}
        permitted = scope(owner, course, sources)
        started = time.perf_counter()
        lexical = self.request(
            "POST",
            "/_search",
            json={
                "size": limit,
                "_source": False,
                "query": {
                    "bool": {"must": [{"match": {"tokens": " ".join(query_terms)}}], "filter": [permitted]}
                },
            },
        )
        lexical_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        semantic = self.request(
            "POST",
            "/_search",
            json={
                "size": limit,
                "_source": False,
                "knn": {
                    "field": "vector",
                    "query_vector": vector,
                    "k": limit,
                    "num_candidates": max(100, limit),
                    "filter": permitted,
                },
            },
        )
        a = [hit["_id"] for hit in lexical["hits"]["hits"]]
        b = [hit["_id"] for hit in semantic["hits"]["hits"]]
        return {
            "bm25": a,
            "vector": b,
            "rrf": rrf(a, b),
            "latency_ms": {"bm25": lexical_ms, "vector": (time.perf_counter() - started) * 1000},
        }

    def close(self):
        self.client.close()

    def delete_namespace(self, row):
        exists = self.client.head("/" + self.index)
        if exists.status_code == 404:
            return
        exists.raise_for_status()
        self.request(
            "POST",
            "/_delete_by_query?refresh=true",
            json={
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {key: row[key]}}
                            for key in ["owner", "course", "asset", "revision", "index_key"]
                        ]
                    }
                }
            },
        )

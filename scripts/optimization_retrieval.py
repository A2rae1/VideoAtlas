"""Real cached CPU embeddings and real Qdrant namespace-GC verification on synthetic owners."""

import json
import tempfile
import time
import uuid
from pathlib import Path

from fastembed import TextEmbedding
from qdrant_client import models
from videoatlas.config import load
from videoatlas.repository import Repository


def main():
    settings = load()
    root = Path(__file__).resolve().parents[1]
    embedding = TextEmbedding(
        model_name=settings.embedding_model,
        cache_dir=str(settings.data / "models/embedding"),
        threads=2,
    )
    report = {
        "scope": "synthetic isolated SQLite plus shared real Qdrant with unique owner filter; real cached CPU model; no LLM",
        "checks": [],
    }
    owner = "r1-gc-" + uuid.uuid4().hex
    foreign = owner + "-other"
    with tempfile.TemporaryDirectory(prefix="videoatlas-vector-audit-") as directory:
        repo = Repository(settings.model_copy(update={"data": Path(directory), "elasticsearch_url": ""}))
        repo._embedding = embedding
        spans = [
            {"id": str(i), "text": text}
            for i, text in enumerate(
                [
                    "先更新数据库，再删除缓存。",
                    "重复消息需要业务幂等处理。",
                    "隔离级别影响并发事务的可见性。",
                ]
            )
        ]
        source = {"id": "synthetic", "name": "synthetic", "revision": 1, "index_key": "old"}
        try:
            start = time.monotonic()
            repo.index(owner, "gc-test", source, spans)
            report["cold_document_index_seconds"] = time.monotonic() - start
            start = time.monotonic()
            repo.index(owner, "gc-test", source | {"index_key": "published"}, spans)
            report["cached_document_index_seconds"] = time.monotonic() - start
            repo.index(foreign, "gc-test", source, spans)
            with repo.connect() as db:
                cache_count = db.execute(
                    "SELECT COUNT(*) FROM embedding_cache WHERE owner=?", (owner,)
                ).fetchone()[0]
                db.execute("UPDATE index_namespace SET created=0")
            assert cache_count == 3
            report["checks"].append(
                {"name": "two generations reuse three cached document vectors", "passed": True}
            )
            removed = repo.prune_namespaces(
                [
                    {"owner": owner, "asset": source["id"], "revision": 1, "index_key": "published"},
                    {"owner": foreign, "asset": source["id"], "revision": 1, "index_key": "old"},
                ],
                time.time() - 86400,
            )
            assert removed == 1
            collection = (
                "atlas_" + __import__("hashlib").sha256(settings.embedding_identity.encode()).hexdigest()[:12]
            )
            client = repo.client()
            for identity, expected in [(owner, 3), (foreign, 3)]:
                count = client.count(
                    collection,
                    count_filter=models.Filter(
                        must=[models.FieldCondition(key="owner", match=models.MatchValue(value=identity))]
                    ),
                    exact=True,
                ).count
                assert count == expected
            assert repo.search(owner, "gc-test", [source | {"index_key": "published"}], "缓存")
            assert repo.scoped(owner, "gc-test", [source]) == []
            report["checks"].append(
                {
                    "name": "real Qdrant removes only orphan namespace; published and foreign-owner points retained",
                    "passed": True,
                }
            )
        finally:
            # Only this test's two unique owners; never delete the shared collection.
            collection = (
                "atlas_" + __import__("hashlib").sha256(settings.embedding_identity.encode()).hexdigest()[:12]
            )
            client = repo.client()
            if client.collection_exists(collection):
                client.delete(
                    collection,
                    points_selector=models.FilterSelector(
                        filter=models.Filter(
                            should=[
                                models.FieldCondition(key="owner", match=models.MatchValue(value=o))
                                for o in [owner, foreign]
                            ]
                        )
                    ),
                    wait=True,
                )
            repo.close()
    (root / ".local/verification/optimization-r1-retrieval.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

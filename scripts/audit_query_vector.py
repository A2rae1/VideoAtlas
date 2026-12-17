"""Run from worker with PYTHONPATH=src and the local MiniLM weights installed."""

from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

from fastembed import TextEmbedding
from videoatlas.repository import Repository


def run():
    root = Path(__file__).resolve().parents[1] / ".local"
    model = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    with TemporaryDirectory(dir=root) as tmp:
        repo = Repository(
            SimpleNamespace(
                data=Path(tmp),
                embedding_model=model,
                embedding_identity=model,
                elasticsearch_url="",
                qdrant_url="",
                embedding_cache_limit=1000,
            )
        )
        repo._embedding = TextEmbedding(
            model_name=model,
            cache_dir=str(root / "worker/models/embedding"),
            threads=2,
            local_files_only=True,
        )
        src = dict(id="v", revision=1, name="test", kind="SUBTITLE")
        queries = ["缓存失效后怎么处理", "事务隔离的作用", "消息重试机制", "如何验证引用"]
        # Isolate local FTS and dense ranking from remote transport and service health.
        repo._publish_vectors = lambda rows: None
        repo.remote_scores = lambda *args: {}
        repo.index(
            "a",
            "c",
            src,
            [
                dict(
                    id=str(i),
                    start_ms=i * 1000,
                    end_ms=i * 1000 + 999,
                    text=queries[i % 4] + str(i),
                    source="SUBTITLE",
                )
                for i in range(40)
            ],
        )
        cached = repo.query_vector

        def baseline(owner, query):
            return repo.embed(query)

        for query in queries:
            assert repo.search("a", "c", [src], query)
        for unique in (False, True):
            times = [[], []]
            for i in range(48):
                query = queries[i % 4] + (str(i) if unique else "")
                pair = []
                for j in (i % 2, 1 - i % 2):
                    repo.query_vector = [baseline, cached][j]
                    start = perf_counter()
                    pair.append(repo.search("a", "c", [src], query))
                    times[j].append((perf_counter() - start) * 1000)
                assert pair[0] == pair[1] and pair[0]
            print(
                "unique",
                unique,
                "median,p95_ms",
                [(round(median(x), 3), round(sorted(x)[45], 3)) for x in times],
            )
        repo.close()


if __name__ == "__main__":
    run()

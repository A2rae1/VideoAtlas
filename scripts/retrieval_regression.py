"""Run the actual Repository ranking with real local embeddings in an isolated SQLite store."""

import argparse
import json
import math
import tempfile
import time
from pathlib import Path

from fastembed import TextEmbedding
from videoatlas.config import Settings
from videoatlas.evidence import diverse
from videoatlas.repository import Repository, terms


def previous_ranking(repo, sources, query):
    vector, tokens = repo.embed(query), set(terms(query))
    scored = []
    for row in repo.scoped("audit", "course", sources):
        body, values = json.loads(row["body"]), json.loads(row["vector"])
        cosine = sum(a * b for a, b in zip(vector, values, strict=True)) / max(
            1e-12, math.sqrt(sum(a * a for a in vector)) * math.sqrt(sum(b * b for b in values))
        )
        hits = len(tokens & set(terms(body["text"])))
        if cosine >= 0.24 or hits:
            scored.append(
                body | {"score": 0.72 * cosine + 0.25 * hits / max(1, len(tokens)) + 0.03 * bool(hits)}
            )
    scored.sort(key=lambda row: row["score"], reverse=True)
    return diverse(scored, 12)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    corpus = json.loads((root / "eval/retrieval.json").read_text(encoding="utf-8"))
    embedding = TextEmbedding(
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        cache_dir=str(root / ".local/worker/models/embedding"),
        threads=2,
    )
    report = {
        "scope": "30 authored queries; actual SQLite/FTS ranking and CPU embeddings; Qdrant offline fallback",
        "queries": [],
    }
    with tempfile.TemporaryDirectory(prefix="atlas-retrieval-r4-") as directory:
        repo = Repository(Settings(_env_file=None, data=Path(directory)))
        repo._embedding = embedding
        repo._publish_vectors = lambda _: None
        repo.remote_scores = lambda *_: {}
        sources = []
        for name in sorted({doc["asset"] for doc in corpus["documents"]}):
            source = {"id": name, "name": name, "revision": 1, "index_key": "published"}
            repo.index(
                "audit",
                "course",
                source,
                [
                    {"id": doc["id"], "text": doc["text"]}
                    for doc in corpus["documents"]
                    if doc["asset"] == name
                ],
            )
            sources.append(source)
        for case in corpus["queries"]:
            start = time.perf_counter()
            hits = repo.search("audit", "course", sources, case["query"], 12)
            ids = [hit["id"] for hit in hits]
            gold = set(case["gold"])
            old = [row["id"] for row in previous_ranking(repo, sources, case["query"])]
            report["queries"].append(
                case
                | {
                    "top12": ids,
                    "recall_at_6": len(gold & set(ids[:6])) / len(gold),
                    "recall_at_12": len(gold & set(ids)) / len(gold),
                    "previous_top12": old,
                    "previous_recall_at_6": len(gold & set(old[:6])) / len(gold),
                    "previous_recall_at_12": len(gold & set(old)) / len(gold),
                    "latency_ms": (time.perf_counter() - start) * 1000,
                }
            )
        repo.close()
    report["mean_recall_at_6"] = sum(row["recall_at_6"] for row in report["queries"]) / len(report["queries"])
    report["mean_recall_at_12"] = sum(row["recall_at_12"] for row in report["queries"]) / len(
        report["queries"]
    )
    report["previous_mean_recall_at_6"] = sum(row["previous_recall_at_6"] for row in report["queries"]) / len(
        report["queries"]
    )
    report["previous_mean_recall_at_12"] = sum(
        row["previous_recall_at_12"] for row in report["queries"]
    ) / len(report["queries"])
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "queries"}))


if __name__ == "__main__":
    main()

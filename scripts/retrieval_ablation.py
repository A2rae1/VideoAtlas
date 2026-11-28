"""Compare hybrid ranking on existing evidence and an authored teaching regression set."""

import argparse
import json
import math
import sqlite3
from collections import Counter
from pathlib import Path

import numpy as np
from fastembed import TextEmbedding
from videoatlas.repository import terms


def evaluate(documents, queries, model):
    vectors = np.array([row["vector"] for row in documents])
    corpus = [terms(row["text"]) for row in documents]
    lengths = np.array([len(tokens) for tokens in corpus])
    frequency = Counter(token for tokens in corpus for token in set(tokens))
    average = float(np.mean(lengths))
    results = []
    for query in queries:
        q = next(model.query_embed(query["query"]))
        cosine = (vectors @ q) / np.maximum(1e-12, np.linalg.norm(vectors, axis=1) * np.linalg.norm(q))
        tokens = set(terms(query["query"]))
        bm25, overlap = [], []
        for words in corpus:
            count = Counter(words)
            score = 0.0
            for token in tokens & count.keys():
                idf = math.log(1 + (len(corpus) - frequency[token] + 0.5) / (frequency[token] + 0.5))
                score += (
                    idf * count[token] * 2.2 / (count[token] + 1.2 * (0.25 + 0.75 * len(words) / average))
                )
            bm25.append(score)
            overlap.append(len(tokens & count.keys()) / max(1, len(tokens)))
        order = np.argsort(-cosine)
        lexical = np.argsort(-np.array(bm25))
        old = cosine * 0.72 + np.array(overlap) * 0.25 + np.array([s > 0 for s in bm25]) * 0.03
        rankings = {"weighted": np.argsort(-old)}
        for constant in (10, 60):
            scores = np.zeros(len(documents))
            for ranked, sparse in ((order[:128], False), (lexical[:128], True)):
                for position, index in enumerate(ranked, 1):
                    if sparse and bm25[index] == 0:
                        continue
                    scores[index] += 1 / (constant + position)
            rankings[f"rrf{constant}"] = np.argsort(-scores)
        row = {"id": query["id"], "query": query["query"], "gold": query["gold"], "methods": {}}
        for name, ranking in rankings.items():
            ids = [documents[i]["id"] for i in ranking[:12]]
            gold = set(query["gold"])
            row["methods"][name] = {
                "top12": ids,
                "recall6": len(gold & set(ids[:6])) / len(gold),
                "recall12": len(gold & set(ids)) / len(gold),
            }
        results.append(row)
    return {
        "queries": results,
        "mean_recall": {
            name: {
                metric: sum(row["methods"][name][metric] for row in results) / len(results)
                for metric in ("recall6", "recall12")
            }
            for name in rankings
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    data = project / ".local/worker"
    model = TextEmbedding(
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        cache_dir=str(data / "models/embedding"),
        threads=2,
    )
    authored = json.loads((project / "eval/retrieval.json").read_text(encoding="utf-8"))
    vectors = list(model.embed([doc["text"] for doc in authored["documents"]], batch_size=16))
    synthetic = [
        doc | {"vector": vector.tolist()} for doc, vector in zip(authored["documents"], vectors, strict=True)
    ]
    original = json.loads(
        (project / ".local/verification/optimization-r1-live.json").read_text(encoding="utf-8")
    )
    with sqlite3.connect(f"file:{(data / 'evidence.sqlite3').resolve().as_posix()}?mode=ro", uri=True) as db:
        selected = db.execute(
            "SELECT body,vector FROM span WHERE asset=? AND course=? AND revision="
            "(SELECT MAX(revision) FROM span WHERE asset=?)",
            (original["asset"], original["course"], original["asset"]),
        ).fetchall()
    documents = [json.loads(body) | {"vector": json.loads(vector)} for body, vector in selected]
    documents = list({doc["id"]: doc for doc in documents}.values())
    seeds = json.loads(
        (project.parent / "项目八股/审查/2026-11-14/视频引用评测种子.json").read_text(encoding="utf-8")
    )
    queries = [
        {"id": case["id"], "query": case["question"], "gold": case["support_all"]}
        for case in seeds["cases"]
        if case["support_all"] and "source_range_ms" not in case
    ]
    report = {
        "scope": "offline local embeddings; 30 teaching queries and 4 previously debugged real-video questions",
        "video_sha256": seeds["source_sha256"],
        "authored": evaluate(synthetic, authored["queries"], model),
        "real": evaluate(documents, queries, model),
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({kind: report[kind]["mean_recall"] for kind in ("authored", "real")}))


if __name__ == "__main__":
    main()

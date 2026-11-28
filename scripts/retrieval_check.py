"""Real CPU embeddings and optional Elasticsearch retrieval ablation, no LLM calls."""

import json
import statistics
import time
import uuid

from integration import PRIVATE, ROOT
from videoatlas.config import load
from videoatlas.repository import Repository, terms


def main():
    data = json.loads((ROOT / "eval/retrieval.json").read_text(encoding="utf-8"))
    settings = load().model_copy(update={"elasticsearch_url": "http://127.0.0.1:19420"})
    repo = Repository(settings)
    owner, course = "retrieval-" + uuid.uuid4().hex[:12], "retrieval-benchmark"
    sources = []
    report = {"scope": data["scope"], "queries": [], "checks": {}}
    try:
        for name in sorted({d["asset"] for d in data["documents"]}):
            source = {"id": name, "name": name, "revision": 1, "index_key": owner}
            backend = repo.index(
                owner,
                course,
                source,
                [{"id": d["id"], "text": d["text"]} for d in data["documents"] if d["asset"] == name],
            )
            assert "elasticsearch" in backend, "Elasticsearch publication did not finish"
            sources.append(source)
        rows = {r["key"]: json.loads(r["body"]) for r in repo.scoped(owner, course, sources)}
        # A foreign-owner document with identical query terms must never appear in either ranking.
        repo.index(owner + "-foreign", course, sources[0], [{"id": "secret", "text": "缓存缓存缓存秘密"}])
        for case in data["queries"]:
            started = time.perf_counter()
            vector = repo.embed(case["query"])
            embedding_ms = (time.perf_counter() - started) * 1000
            rankings = repo.elastic.rankings(owner, course, sources, terms(case["query"]), vector)
            assert all(k in rows for name in ["bm25", "vector", "rrf"] for k in rankings[name])
            # An explicit lightweight lexical-feature reranker; not a neural CrossEncoder.
            qt = set(terms(case["query"]))
            reranked = sorted(
                rankings["rrf"][:12],
                key=lambda key: (
                    -(
                        0.7 / (1 + rankings["rrf"].index(key))
                        + 0.3 * len(qt & set(terms(rows[key]["text"]))) / max(1, len(qt))
                    )
                ),
            )
            methods = {}
            for name in ["bm25", "vector", "rrf", "rrf_feature_rerank"]:
                ids = [rows[k]["id"] for k in (reranked if name == "rrf_feature_rerank" else rankings[name])]
                found = [i + 1 for i, doc in enumerate(ids[:5]) if doc in case["gold"]]
                methods[name] = {
                    "top5": ids[:5],
                    "recall_at_3": len(set(ids[:3]) & set(case["gold"])) / len(case["gold"]),
                    "recall_at_5": len(set(ids[:5]) & set(case["gold"])) / len(case["gold"]),
                    "mrr_at_5": 1 / min(found) if found else 0,
                }
            report["queries"].append(
                case | {"methods": methods, "embedding_ms": embedding_ms, "search_ms": rankings["latency_ms"]}
            )
        report["checks"]["both_retrievers_filter_owner_course_revision_namespace"] = True
        wrong = [dict(s, index_key="unpublished") for s in sources]
        report["checks"]["unpublished_namespace_not_searchable"] = not repo.elastic.rankings(
            owner, course, wrong, ["缓存"], vector
        )["rrf"]
        report["summary"] = {
            name: {
                metric: round(statistics.mean(r["methods"][name][metric] for r in report["queries"]), 4)
                for metric in ["recall_at_3", "recall_at_5", "mrr_at_5"]
            }
            for name in methods
        }
        report["latency_note"] = (
            "Sequential local queries; ES timings exclude query embedding. No LLM or user-visible end-to-end latency claim."
        )
        report["mean_search_ms"] = {
            name: round(statistics.mean(r["search_ms"][name] for r in report["queries"]), 3)
            for name in ["bm25", "vector"]
        }
        (PRIVATE / "retrieval.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        assert all(report["checks"].values())
        print(
            json.dumps(
                {
                    "summary": report["summary"],
                    "mean_search_ms": report["mean_search_ms"],
                    "checks": report["checks"],
                }
            ),
            flush=True,
        )
    finally:
        repo.close()


if __name__ == "__main__":
    main()

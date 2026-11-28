"""Check saved live answers against the scoped local source index without calling a model."""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--corpus-manifest", type=Path)
    parser.add_argument(
        "--dataset", type=Path, help="Explicit new question plan; retain source-manifest checks"
    )
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    original = json.loads(
        (args.corpus_manifest or project / ".local/verification/optimization-r1-live.json").read_text(
            encoding="utf-8"
        )
    )
    database = (project / ".local/worker/evidence.sqlite3").as_uri() + "?mode=ro"
    cases, count = [], 0
    with sqlite3.connect(database, uri=True) as connection:
        for path in args.reports:
            report = json.loads(path.read_text(encoding="utf-8-sig"))
            identity_key = "source_hashes" if "source_hashes" in original else "source_sha256"
            assert report[identity_key] == original[identity_key], "Different video input"
            if args.dataset:
                assert report["dataset_sha256"] == hashlib.sha256(args.dataset.read_bytes()).hexdigest(), (
                    "Changed question plan"
                )
            elif "dataset_sha256" in original:
                assert report["dataset_sha256"] == original["dataset_sha256"], (
                    "Changed pre-annotated questions"
                )
            for result in report["results"]:
                allowed = set(original["assets"].values()) if "assets" in original else {original["asset"]}
                if "assets" in original and result.get("source") is not None:
                    allowed = {original["assets"][result["source"]]}
                for citation in result["citations"]:
                    stored = connection.execute(
                        "SELECT course,body FROM span WHERE key=?", (citation["key"],)
                    ).fetchone()
                    assert stored and stored[0] == original["course"], "Citation outside the evaluated course"
                    source = json.loads(stored[1])
                    assert source["asset_id"] in allowed, "Citation outside the selected video(s)"
                    for key in ("asset_id", "revision", "start_ms", "end_ms", "source"):
                        assert citation[key] == source.get(key), f"Changed metadata: {key}"
                    assert citation["span_id"] == source["id"]
                    assert citation["quote"] in source["text"] and len(citation["quote"]) <= 120
                    count += 1
                cases.append(
                    {
                        "id": result["id"],
                        "job_id": result["job_id"],
                        "state": result["state"],
                        "citation_count": len(result["citations"]),
                    }
                )
    output = {
        "scope": "Exact original excerpts and metadata only; not semantic correctness",
        "cases": cases,
        "citations_checked": count,
    }
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Checked {len(cases)} cases and {count} original excerpts; no model calls")


if __name__ == "__main__":
    main()

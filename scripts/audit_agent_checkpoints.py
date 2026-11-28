"""Inspect saved graph states for the questions in a local evaluation dataset."""

import argparse
import json
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    dataset = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
    questions = {case["question"]: case["id"] for case in dataset["cases"]}
    found = {}
    database = Path(__file__).resolve().parents[1] / ".local/worker/graph.sqlite3"
    with SqliteSaver.from_conn_string(str(database)) as saver:
        for entry in saver.list(None):
            state = entry.checkpoint["channel_values"]
            identity = questions.get(state.get("question"))
            if identity is None or identity in found:
                continue
            found[identity] = {
                "thread": entry.config["configurable"]["thread_id"],
                "rounds": state.get("rounds"),
                "error": state.get("error"),
                "response": state.get("response"),
                "retrieved": list(state.get("seen", {}).values()),
            }
            if len(found) == len(questions):
                break
    args.report.write_text(json.dumps(found, ensure_ascii=False, indent=2), encoding="utf-8")
    for identity, state in found.items():
        print(identity, state["rounds"], state["error"])


if __name__ == "__main__":
    main()

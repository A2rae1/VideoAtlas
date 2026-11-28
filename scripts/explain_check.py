"""Read-only MySQL plan comparison; no schema or application data changes."""

import json
import re
import subprocess

from integration import PRIVATE


def sql(query):
    return subprocess.check_output(
        [
            "docker",
            "exec",
            "-i",
            "videoatlas-mysql-1",
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_PASSWORD" exec mysql -u"$MYSQL_USER" -N -B --raw videoatlas',
        ],
        input=query,
        text=True,
        encoding="utf-8",
        timeout=20,
    )


def main():
    owner, key = sql("SELECT owner_id,idempotency_key FROM work_job LIMIT 1;").strip().split("\t")
    assert re.fullmatch(r"[a-f0-9-]{36}", owner) and re.fullmatch(r"[a-f0-9]{64}", key)
    indexes = set()
    for line in sql("SHOW INDEX FROM work_job;").splitlines():
        row = line.split("\t")
        if row[4] == "owner_id":
            assert re.fullmatch(r"[a-zA-Z0-9_]+", row[2])
            indexes.add(row[2])
    where = f" WHERE owner_id='{owner}' AND idempotency_key='{key}'"
    normal = "SELECT id FROM work_job" + where
    baseline = (
        "SELECT id FROM work_job IGNORE INDEX (" + ",".join(f"`{i}`" for i in sorted(indexes)) + ")" + where
    )
    report = {
        "scope": "read-only local task table; explicitly ignored candidate indexes for controlled comparison; no production speed claim",
        "queries": {},
    }
    for name, query in [("indexed", normal), ("indexes_ignored", baseline)]:
        report["queries"][name] = {
            "plan": json.loads(sql("EXPLAIN FORMAT=JSON " + query)),
            "actual_tree": sql("EXPLAIN ANALYZE " + query),
        }
    table = report["queries"]["indexed"]["plan"]["query_block"]["table"]
    assert table["access_type"] == "const" and table["used_key_parts"] == ["owner_id", "idempotency_key"]
    assert report["queries"]["indexes_ignored"]["plan"]["query_block"]["table"]["access_type"] == "ALL"
    (PRIVATE / "explain.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        "PASS real MySQL composite idempotency index const lookup versus controlled full scan; actual plans saved"
    )


if __name__ == "__main__":
    main()

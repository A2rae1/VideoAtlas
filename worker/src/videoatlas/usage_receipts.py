"""Durable usage-only receipts; replay accounting without repeating model inference."""

import hashlib
import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from filelock import FileLock, Timeout

log = logging.getLogger("videoatlas.usage")


class UsageReceipts:
    MAX_PENDING = 10000

    @classmethod
    def for_control(cls, data: Path, endpoint: str):
        identity = hashlib.sha256(endpoint.rstrip("/").encode()).hexdigest()[:24]
        return cls(data / "usage" / identity)

    def __init__(self, data: Path, clock=time.time):
        data.mkdir(parents=True, exist_ok=True)
        self.path = data / "usage-receipts.sqlite"
        self.lock = FileLock(data / "usage-replay.lock")
        self.clock = clock
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS receipt(
                call TEXT PRIMARY KEY, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING',
                attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0,
                error_kind TEXT, created REAL NOT NULL)""")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                yield db
        finally:
            db.close()

    def ensure_capacity(self):
        with self.connect() as db:
            if db.execute("SELECT COUNT(*) FROM receipt").fetchone()[0] >= self.MAX_PENDING:
                raise RuntimeError("USAGE_RECEIPT_BACKLOG")

    def record(self, body: dict):
        allowed = {"call", "input", "output", "reasoning", "latency", "not_sent"}
        if set(body) - allowed or not isinstance(body.get("call"), str) or not 1 <= len(body["call"]) <= 100:
            raise ValueError("Invalid usage receipt")
        value = body | {
            "input": body.get("input", 0),
            "output": body.get("output", 0),
            "reasoning": body.get("reasoning", 0),
            "latency": body.get("latency", 0),
        }
        if "not_sent" in value and type(value["not_sent"]) is not bool:
            raise ValueError("Invalid not-sent flag")
        for name in ("input", "output", "reasoning", "latency"):
            if type(value[name]) is not int or not 0 <= value[name] < 2**63:
                raise ValueError("Invalid usage counter")
        if value["reasoning"] > value["output"] or (
            value.get("not_sent") and (value["input"] or value["output"])
        ):
            raise ValueError("Invalid usage relation")
        serialized = json.dumps(value, sort_keys=True)
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO receipt(call,body,created) VALUES(?,?,?)",
                (value["call"], serialized, self.clock()),
            )
            if (
                db.execute("SELECT body FROM receipt WHERE call=?", (value["call"],)).fetchone()[0]
                != serialized
            ):
                raise ValueError("Conflicting receipt for the same model call")

    def stats(self):
        with self.connect() as db:
            rows = db.execute("SELECT state,COUNT(*),MIN(created) FROM receipt GROUP BY state").fetchall()
        return {
            state: {"count": count, "oldest_seconds": max(0, self.clock() - oldest)}
            for state, count, oldest in rows
        }

    def _deliver(self, db, control, call, body, attempts):
        try:
            control.post("budget/settle", json.loads(body))
        except RuntimeError as error:
            if str(error) != "MODEL_BUDGET_LIMIT":
                raise
            db.execute(
                "UPDATE receipt SET state='REVIEW',attempts=attempts+1,error_kind='BUDGET_CONFLICT' WHERE call=?",
                (call,),
            )
            db.commit()
            log.warning("usage_settlement_deferred state=REVIEW type=BUDGET_CONFLICT")
            return False
        except (httpx.TransportError, httpx.HTTPStatusError) as error:
            status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
            permanent = status is not None and 400 <= status < 500 and status not in {408, 429}
            db.execute(
                "UPDATE receipt SET state=?,attempts=attempts+1,next_try=?,error_kind=? WHERE call=?",
                (
                    "REVIEW" if permanent else "PENDING",
                    self.clock() + min(300, 2 ** min(attempts + 1, 8)),
                    type(error).__name__,
                    call,
                ),
            )
            db.commit()
            log.warning(
                "usage_settlement_deferred state=%s type=%s",
                "REVIEW" if permanent else "PENDING",
                type(error).__name__,
            )
            return False
        db.execute("DELETE FROM receipt WHERE call=? AND body=?", (call, body))
        db.commit()
        return True

    def deliver(self, control, call: str):
        try:
            with self.lock.acquire(timeout=0), self.connect() as db:
                row = db.execute(
                    "SELECT body,attempts,state FROM receipt WHERE call=?", (call,)
                ).fetchone()
                if row is None:
                    return True
                if row[2] != "PENDING":
                    return False
                return self._deliver(db, control, call, row[0], row[1])
        except Timeout:
            return False

    def replay(self, control, limit=8):
        if not 1 <= limit <= 32:
            raise ValueError("Bounded replay required")
        try:
            with self.lock.acquire(timeout=0), self.connect() as db:
                rows = db.execute(
                    "SELECT call,body,attempts FROM receipt WHERE state='PENDING' AND next_try<=?"
                    " ORDER BY created,call LIMIT ?",
                    (self.clock(), limit),
                ).fetchall()
                return sum(self._deliver(db, control, *row) for row in rows)
        except Timeout:
            return 0

import hashlib
import importlib.metadata
import json
import math
import re
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager

import httpx
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from .config import Settings
from .elastic import ElasticIndex
from .evidence import diverse
from .telemetry import span as trace_span


def terms(text: str) -> list[str]:
    result = re.findall(r"[a-z0-9_]+", text.lower())
    for fragment in re.findall(r"[\u3400-\u9fff]+", text):
        result += [fragment[i : i + 2] for i in range(max(1, len(fragment) - 1))]
    return result


class Repository:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.path = settings.data / "evidence.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._embedding = None
        self._embedding_lock = threading.Lock()
        self._queries = OrderedDict()
        self._query_lock = threading.Lock()
        self._qdrant = None
        self._qdrant_lock = threading.Lock()
        self.elastic = (
            ElasticIndex(settings.elasticsearch_url, settings.embedding_identity)
            if settings.elasticsearch_url
            else None
        )
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS span(
                    key TEXT PRIMARY KEY,owner TEXT NOT NULL,course TEXT NOT NULL,asset TEXT NOT NULL,
                    revision INTEGER NOT NULL,span_id TEXT NOT NULL,body TEXT NOT NULL,vector TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS ix_scope ON span(owner,course,asset,revision);
                CREATE VIRTUAL TABLE IF NOT EXISTS lexical USING fts5(key UNINDEXED,tokens);
                CREATE TABLE IF NOT EXISTS remote_manifest(backend TEXT,owner TEXT,asset TEXT,revision INTEGER,index_key TEXT,
                    PRIMARY KEY(backend,owner,asset,revision,index_key));
                CREATE TABLE IF NOT EXISTS model_cache(key TEXT PRIMARY KEY,body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS embedding_cache(owner TEXT,model TEXT,text_hash TEXT,vector TEXT,last_used REAL,
                    PRIMARY KEY(owner,model,text_hash));
                CREATE INDEX IF NOT EXISTS ix_embedding_lru ON embedding_cache(last_used);
                CREATE TABLE IF NOT EXISTS index_namespace(owner TEXT,course TEXT,asset TEXT,revision INTEGER,index_key TEXT,created REAL,
                    PRIMARY KEY(owner,asset,revision,index_key));
            """)

            columns = {row[1] for row in db.execute("PRAGMA table_info(span)")}
            if "index_key" not in columns:
                db.execute("ALTER TABLE span ADD COLUMN index_key TEXT NOT NULL DEFAULT ''")
            namespace_columns = {row[1] for row in db.execute("PRAGMA table_info(index_namespace)")}
            if "model" not in namespace_columns:
                db.execute("ALTER TABLE index_namespace ADD COLUMN model TEXT NOT NULL DEFAULT ''")
            db.execute(
                "CREATE INDEX IF NOT EXISTS ix_publication ON span(owner,course,asset,revision,index_key)"
            )

    def client(self):
        with self._qdrant_lock:
            if self._qdrant is None:
                from qdrant_client import QdrantClient

                self._qdrant = QdrantClient(url=self.settings.qdrant_url, timeout=6)
            return self._qdrant

    def close(self):
        if self.elastic:
            self.elastic.close()
        with self._qdrant_lock:
            if self._qdrant is not None:
                self._qdrant.close()
                self._qdrant = None

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def embed(self, text: str) -> list[float]:
        with self._embedding_lock:
            self.load_embedding()
        return next(self._embedding.query_embed(text)).tolist()

    def query_vector(self, owner, query):
        key = (owner, self.settings.embedding_identity, hashlib.sha256(query.encode()).digest())
        with self._query_lock:
            cached = self._queries.get(key)
            if cached is not None:
                self._queries.move_to_end(key)
                return list(cached)
        vector = self.embed(query)
        if vector and all(math.isfinite(x) for x in vector):
            with self._query_lock:
                self._queries[key] = tuple(vector)
                self._queries.move_to_end(key)
                if len(self._queries) > 128:
                    self._queries.popitem(last=False)
        return vector

    def load_embedding(self):
        if self._embedding is None:
            with trace_span("embedding.load", embedding_model=self.settings.embedding_model):
                from fastembed import TextEmbedding

                self._embedding = TextEmbedding(
                    model_name=self.settings.embedding_model,
                    cache_dir=str(self.settings.data / "models/embedding"),
                    threads=2,
                )

    def index(self, owner: str, course: str, asset: dict, spans: list[dict], ensure=lambda: None) -> str:
        if not spans and asset.get("kind") != "VIDEO":
            raise ValueError("Only validated videos may publish without text evidence")
        namespace = asset.get("index_key", "")
        content = []
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO index_namespace VALUES(?,?,?,?,?,?,?)",
                (
                    owner,
                    course,
                    asset["id"],
                    asset["revision"],
                    namespace,
                    time.time(),
                    self.settings.embedding_identity,
                ),
            )
        with trace_span("index.embedding", index_span_count=len(spans)):
            vectors = self.document_vectors(owner, [span["text"] for span in spans], ensure)
        for span, vector in zip(spans, vectors, strict=True):
            ensure()
            key = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL, f"{owner}/{asset['id']}/{asset['revision']}/{namespace}/{span['id']}"
                )
            )
            body = span | {
                "key": key,
                "asset_id": asset["id"],
                "asset_name": asset["name"],
                "revision": asset["revision"],
                "owner": owner,
                "course": course,
                "index_key": namespace,
            }
            content.append(
                (
                    key,
                    owner,
                    course,
                    asset["id"],
                    asset["revision"],
                    span["id"],
                    json.dumps(body, ensure_ascii=False),
                    json.dumps(vector),
                    namespace,
                )
            )
        ensure()
        with trace_span("index.sqlite", index_span_count=len(content)), self.connect() as db:
            db.execute(
                "DELETE FROM remote_manifest WHERE owner=? AND asset=? AND revision=? AND index_key=?",
                (owner, asset["id"], asset["revision"], namespace),
            )
            prior = [
                r[0]
                for r in db.execute(
                    "SELECT key FROM span WHERE owner=? AND asset=? AND revision=? AND index_key=?",
                    (owner, asset["id"], asset["revision"], namespace),
                )
            ]
            db.executemany("DELETE FROM lexical WHERE key=?", [(key,) for key in prior])
            db.execute(
                "DELETE FROM span WHERE owner=? AND asset=? AND revision=? AND index_key=?",
                (owner, asset["id"], asset["revision"], namespace),
            )
            db.executemany(
                "INSERT INTO span(key,owner,course,asset,revision,span_id,body,vector,index_key) VALUES(?,?,?,?,?,?,?,?,?)",
                content,
            )
            db.executemany(
                "INSERT INTO lexical VALUES(?,?)",
                [(row[0], " ".join(terms(json.loads(row[6])["text"]))) for row in content],
            )
        if not content:
            # The scoped namespace exists for lifecycle/coverage, with no invented
            # text, empty embeddings or a misleading remote collection manifest.
            return "visual-only"
        backend = "local-vector+fts"
        try:
            with trace_span("index.qdrant", index_span_count=len(content)):
                self._publish_vectors(content)
            with self.connect() as db:
                db.execute(
                    "INSERT OR IGNORE INTO remote_manifest VALUES('qdrant',?,?,?,?)",
                    (owner, asset["id"], asset["revision"], namespace),
                )
            backend = "qdrant+fts"
        except (httpx.HTTPError, ResponseHandlingException, UnexpectedResponse, ConnectionError):
            # Exact scope is still applied to local vectors; outage never broadens visibility.
            pass
        if self.elastic:
            try:
                self.elastic.publish(content, terms)
                with self.connect() as db:
                    db.execute(
                        "INSERT OR IGNORE INTO remote_manifest VALUES('elastic',?,?,?,?)",
                        (owner, asset["id"], asset["revision"], namespace),
                    )
                backend = "elasticsearch-rrf+" + backend
            except (httpx.HTTPError, ValueError):
                pass
        return backend

    def document_vectors(self, owner, texts, ensure):
        signature = self.settings.embedding_identity + ":" + importlib.metadata.version("fastembed")
        # Group close lengths to reduce tokenizer padding, then restore the
        # transcript order so each vector stays attached to its original span.
        ordered = sorted(enumerate(texts), key=lambda item: len(item[1]))
        result: list[list[float]] = [[] for _ in texts]
        for offset in range(0, len(ordered), 16):
            ensure()
            batch = ordered[offset : offset + 16]
            hashes = [hashlib.sha256(text.encode()).hexdigest() for _, text in batch]
            with self._embedding_lock:
                with self.connect() as db:
                    found = {
                        row["text_hash"]: json.loads(row["vector"])
                        for row in db.execute(
                            "SELECT text_hash,vector FROM embedding_cache WHERE owner=? AND model=? AND text_hash IN ("
                            + ",".join("?" for _ in hashes)
                            + ")",
                            [owner, signature] + hashes,
                        )
                    }
                missing = {
                    key: text for key, (_, text) in zip(hashes, batch, strict=True) if key not in found
                }
                if missing:
                    self.load_embedding()
                    with trace_span("embedding.compute", embedding_batch_count=len(missing)):
                        for key, vector in zip(
                            missing, self._embedding.embed(list(missing.values()), batch_size=16), strict=True
                        ):
                            found[key] = vector.tolist()
                ensure()
                now = time.time()
                with self.connect() as db:
                    db.executemany(
                        "INSERT OR REPLACE INTO embedding_cache VALUES(?,?,?,?,?)",
                        [(owner, signature, key, json.dumps(found[key]), now) for key in set(hashes)],
                    )
                    if missing:
                        db.execute(
                            "DELETE FROM embedding_cache WHERE rowid IN (SELECT rowid FROM embedding_cache ORDER BY last_used DESC LIMIT -1 OFFSET ?)",
                            (self.settings.embedding_cache_limit,),
                        )
            for (index, _), key in zip(batch, hashes, strict=True):
                result[index] = found[key]
        return result

    def prune_namespaces(self, retained, older_than, ensure=lambda: None):
        """Only delete aged, unreferenced namespaces using an authoritative control-plane snapshot."""
        protected = {(r["owner"], r["asset"], int(r["revision"]), r["index_key"]) for r in retained}
        removed = 0
        with self.connect() as db:
            candidates = [
                dict(row)
                for row in db.execute("SELECT * FROM index_namespace WHERE created<?", (older_than,))
            ]
        for row in candidates:
            ensure()
            identity = (row["owner"], row["asset"], row["revision"], row["index_key"])
            if identity in protected:
                continue
            if not row["model"]:
                continue
            self.delete_remote_namespace(row)
            ensure()
            with self.connect() as db:
                args = [row["owner"], row["asset"], row["revision"], row["index_key"]]
                keys = [
                    r[0]
                    for r in db.execute(
                        "SELECT key FROM span WHERE owner=? AND asset=? AND revision=? AND index_key=?", args
                    )
                ]
                db.executemany("DELETE FROM lexical WHERE key=?", [(key,) for key in keys])
                db.execute("DELETE FROM span WHERE owner=? AND asset=? AND revision=? AND index_key=?", args)
                db.execute(
                    "DELETE FROM remote_manifest WHERE owner=? AND asset=? AND revision=? AND index_key=?",
                    args,
                )
                db.execute(
                    "DELETE FROM index_namespace WHERE owner=? AND asset=? AND revision=? AND index_key=?",
                    args,
                )
            removed += 1
        return removed

    def delete_remote_namespace(self, row):
        from qdrant_client import models

        client = self.client()
        collection = "atlas_" + hashlib.sha256(row["model"].encode()).hexdigest()[:12]
        if client.collection_exists(collection):
            selected = models.Filter(
                must=[
                    models.FieldCondition(key=key, match=models.MatchValue(value=row[key]))
                    for key in ["owner", "course", "asset", "revision", "index_key"]
                ]
            )
            client.delete(collection, points_selector=models.FilterSelector(filter=selected), wait=True)
        if self.elastic:
            if row["model"] == self.settings.embedding_identity:
                self.elastic.delete_namespace(row)
            else:
                historical = ElasticIndex(self.settings.elasticsearch_url, row["model"])
                try:
                    historical.delete_namespace(row)
                finally:
                    historical.close()

    def _publish_vectors(self, rows: list[tuple]):
        from qdrant_client import models

        client = self.client()
        collection = "atlas_" + hashlib.sha256(self.settings.embedding_identity.encode()).hexdigest()[:12]
        if not client.collection_exists(collection):
            try:
                client.create_collection(
                    collection,
                    vectors_config=models.VectorParams(
                        size=len(json.loads(rows[0][7])), distance=models.Distance.COSINE
                    ),
                )
            except Exception:
                if not client.collection_exists(collection):
                    raise
        for offset in range(0, len(rows), 64):
            client.upsert(
                collection,
                points=[
                    models.PointStruct(
                        id=row[0],
                        vector=json.loads(row[7]),
                        payload={
                            "owner": row[1],
                            "course": row[2],
                            "asset": row[3],
                            "revision": row[4],
                            "index_key": row[8],
                        },
                    )
                    for row in rows[offset : offset + 64]
                ],
                wait=True,
            )

    def scope(self, owner: str, course: str, sources: list[dict], prefix=""):
        p = prefix
        conditions = " OR ".join(f"({p}asset=? AND {p}revision=? AND {p}index_key=?)" for _ in sources)
        args = [owner, course]
        for source in sources:
            model = source.get("embedding_model")
            if model and model != self.settings.embedding_identity:
                raise ValueError("EMBEDDING_REINDEX_REQUIRED")
            args += [source["id"], source["revision"], source.get("index_key", "")]
        return f"{p}owner=? AND {p}course=? AND (" + (conditions or "0") + ")", args

    def coverage(self, owner, course, sources):
        sql, args = self.scope(owner, course, sources)
        with self.connect() as db:
            rows = db.execute(
                "SELECT asset,revision,json_extract(body,'$.source') channel,COUNT(*) n FROM span WHERE "
                + sql
                + " GROUP BY asset,revision,channel",
                args,
            ).fetchall()
            namespaces = db.execute(
                "SELECT asset,revision FROM index_namespace WHERE " + sql, args
            ).fetchall()
        assets = {}
        for row in rows:
            item = assets.setdefault(
                row["asset"],
                {"asset_id": row["asset"], "revision": row["revision"], "channels": {}, "indexed_spans": 0},
            )
            item["channels"][row["channel"] or "UNKNOWN"] = row["n"]
            item["indexed_spans"] += row["n"]
        videos = {s["id"] for s in sources if s.get("kind") == "VIDEO"}
        for row in namespaces:
            if row["asset"] in videos and row["asset"] not in assets:
                assets[row["asset"]] = {
                    "asset_id": row["asset"],
                    "revision": row["revision"],
                    "channels": {},
                    "indexed_spans": 0,
                    "visual_inspection_available": True,
                }
        return {
            "assets": list(assets.values())[:16],
            "truncated": len(assets) > 16,
            "scope": "selected current indexed materials; not all visual information",
        }

    def scoped(self, owner: str, course: str, sources: list[dict], keys=None) -> list[dict]:
        sql, args = self.scope(owner, course, sources)
        if keys is not None:
            if not keys:
                return []
            sql += " AND key IN (" + ",".join("?" for _ in keys) + ")"
            args += list(keys)
        with self.connect() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM span WHERE " + sql + " LIMIT 20001", args)]
        if len(rows) > 20000:
            raise ValueError("LOCAL_RETRIEVAL_SCOPE_TOO_LARGE")
        return rows

    def timeline(self, owner, course, sources, start_ms, end_ms, *, source=None, limit=16):
        sql, args = self.scope(owner, course, sources)
        sql += " AND json_extract(body,'$.end_ms')>? AND json_extract(body,'$.start_ms')<?"
        args += [start_ms, end_ms]
        if source:
            sql += " AND json_extract(body,'$.source')=?"
            args.append(source)
        with self.connect() as db:
            return [
                json.loads(row["body"])
                for row in db.execute(
                    "SELECT body FROM span WHERE "
                    + sql
                    + " ORDER BY json_extract(body,'$.start_ms'),key LIMIT ?",
                    args + [limit],
                )
            ]

    def remote_ready(self, backend, owner, sources):
        with self.connect() as db:
            return all(
                db.execute(
                    "SELECT 1 FROM remote_manifest WHERE backend=? AND owner=? AND asset=? AND revision=? AND index_key=?",
                    (backend, owner, s["id"], s["revision"], s.get("index_key", "")),
                ).fetchone()
                for s in sources
            )

    def search(self, owner: str, course: str, sources: list[dict], query: str, limit: int = 6) -> list[dict]:
        if not sources:
            return []
        sql, args = self.scope(owner, course, sources)
        with self.connect() as db:
            if db.execute("SELECT 1 FROM span WHERE " + sql + " LIMIT 1", args).fetchone() is None:
                return []
        query_terms = terms(query)
        vector = self.query_vector(owner, query)
        if self.elastic and self.remote_ready("elastic", owner, sources):
            try:
                ranking = self.elastic.rankings(owner, course, sources, query_terms, vector)["rrf"]
                candidates = {
                    row["key"]: json.loads(row["body"])
                    for row in self.scoped(owner, course, sources, ranking)
                }
                results = []
                for rank, key in enumerate(ranking):
                    if key in candidates:
                        results.append(candidates[key] | {"score": round(1 / (61 + rank), 6)})
                return diverse(results, max(1, min(limit, 12)))
            except (httpx.HTTPError, ValueError, KeyError):
                pass
        remote = self.remote_scores(owner, course, sources, vector)
        lexical = {}
        if query_terms:
            match = " OR ".join('"' + token + '"' for token in dict.fromkeys(query_terms[:40]))
            sql, args = self.scope(owner, course, sources, "s.")
            with self.connect() as db:
                lexical = {
                    row["key"]: -row["score"]
                    for row in db.execute(
                        "SELECT s.key,bm25(lexical) score FROM lexical JOIN span s ON s.key=lexical.key WHERE lexical MATCH ? AND "
                        + sql
                        + " ORDER BY score LIMIT 128",
                        [match] + args,
                    )
                }
        candidates = set(remote) | set(lexical) if remote else None
        rows = self.scoped(owner, course, sources, candidates)
        bodies, dense = {}, {}
        for row in rows:
            if remote and row["key"] not in remote and row["key"] not in lexical:
                continue
            body = json.loads(row["body"])
            v = json.loads(row["vector"])
            cosine = (
                remote.get(row["key"])
                if row["key"] in remote
                else sum(a * b for a, b in zip(vector, v, strict=True))
                / max(1e-12, math.sqrt(sum(x * x for x in vector)) * math.sqrt(sum(x * x for x in v)))
            )
            hits = sum(1 for term in set(query_terms) if term in terms(body["text"]))
            if cosine >= 0.24 or hits:
                bodies[row["key"]] = body
                dense[row["key"]] = cosine
        # Dense cosine and BM25 have unrelated scales. Fuse their ranks so a strong
        # exact-term hit remains useful even when its sentence has a weak embedding.
        scores = {}
        for ranking in (dense, lexical):
            ordered = sorted(ranking, key=lambda key: (-ranking[key], key))[:128]
            for position, key in enumerate(ordered, 1):
                if key in bodies:
                    scores[key] = scores.get(key, 0.0) + 1 / (60 + position)
        ordered = sorted(scores, key=lambda key: (-scores[key], key))
        results = [bodies[key] | {"score": round(scores[key], 6)} for key in ordered]
        return diverse(results, max(1, min(limit, 12)))

    def remote_scores(
        self, owner: str, course: str, sources: list[dict], vector: list[float]
    ) -> dict[str, float]:
        from qdrant_client import models

        try:
            if not self.remote_ready("qdrant", owner, sources):
                return {}
            client = self.client()
            collection = "atlas_" + hashlib.sha256(self.settings.embedding_identity.encode()).hexdigest()[:12]
            scoped = models.Filter(
                must=[
                    models.FieldCondition(key="owner", match=models.MatchValue(value=owner)),
                    models.FieldCondition(key="course", match=models.MatchValue(value=course)),
                    models.Filter(
                        should=[
                            models.Filter(
                                must=[
                                    models.FieldCondition(
                                        key="asset", match=models.MatchValue(value=source["id"])
                                    ),
                                    models.FieldCondition(
                                        key="revision", match=models.MatchValue(value=source["revision"])
                                    ),
                                    models.FieldCondition(
                                        key="index_key",
                                        match=models.MatchValue(value=source.get("index_key", "")),
                                    ),
                                ]
                            )
                            for source in sources
                        ]
                    ),
                ]
            )
            result = client.query_points(
                collection_name=collection, query=vector, query_filter=scoped, limit=48
            )
            return {str(point.id): point.score for point in result.points}
        except (httpx.HTTPError, ResponseHandlingException, UnexpectedResponse, ConnectionError):
            return {}

    def read(self, owner: str, course: str, sources: list[dict], keys: list[str]) -> list[dict]:
        if len(keys) > 12:
            raise ValueError("Too many evidence keys")
        allowed = {
            row["key"]: json.loads(row["body"]) for row in self.scoped(owner, course, sources, keys[:12])
        }
        if any(key not in allowed for key in keys):
            raise ValueError("Evidence outside the requested scope")
        return [allowed[key] for key in keys[:12]]

    def cache(self, key: str, value: dict | None = None) -> dict | None:
        with self.connect() as db:
            if value is not None:
                db.execute(
                    "INSERT OR REPLACE INTO model_cache VALUES(?,?)",
                    (key, json.dumps(value, ensure_ascii=False)),
                )
                return value
            row = db.execute("SELECT body FROM model_cache WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

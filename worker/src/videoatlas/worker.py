import hashlib
import json
import logging
import threading
import time
import traceback
import uuid
from dataclasses import asdict
from pathlib import Path

from filelock import FileLock, Timeout
from langgraph.checkpoint.sqlite import SqliteSaver

from .agent import SYSTEM, Agent, direct_transcript
from .answer_cache import AnswerCache, answer_key
from .answer_review import POLICY as REVIEW_POLICY
from .comparison import POLICY as COMPARISON_POLICY
from .config import Settings, load
from .control import Control, Lease, LeaseLost, SourceChanged
from .files import atomic_json
from .llm import Model, ModelUnavailable
from .media import MediaInputError, MediaParser, fingerprint
from .model_gate import ModelGate
from .repository import Repository
from .skill_router import route
from .storage import Storage
from .summarize import attach as attach_chapters
from .summarize import compose as compose_chapters
from .summarize import prepare as prepare_chapters
from .telemetry import (
    TASKS,
    USAGE_RECEIPT_AGE,
    USAGE_RECEIPTS,
    ObservedModel,
    ObservedRepository,
    configure,
    job_parent,
    span,
)
from .usage_receipts import UsageReceipts
from .visual import POLICY as VISUAL_POLICY
from .visual import VisualReader

log = logging.getLogger("videoatlas.worker")


def acquire(lock: FileLock, lease: Lease):
    while True:
        lease.ensure()
        try:
            lock.acquire(timeout=0.5)
            return
        except Timeout:
            pass


def cleanup_media(directory: Path):
    """Caller holds the content writer lock; preserve compact retry checkpoints."""
    try:
        paths = [
            directory / "source.bin",
            directory / "audio.wav",
            directory / "audio.part.wav",
            *(directory / "frames").glob("*.png"),
            *(directory / "frames").glob("*.png.tmp"),
            *directory.glob("page-*.png"),
        ]
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                log.warning("media_cleanup_deferred type=%s", type(error).__name__)
    except OSError as error:
        log.warning("media_cleanup_deferred type=%s", type(error).__name__)


class Worker:
    def __init__(self, settings: Settings):
        self.settings = settings
        configure(settings.data)
        self.control = Control(settings)
        self.repo = ObservedRepository(Repository(settings))
        self.storage = Storage(settings)
        self.parser = MediaParser(settings)
        self.identity = "native-" + uuid.uuid4().hex[:20]
        self.stop = threading.Event()
        self.model_gate = ModelGate(settings.model_workers)
        self.answers = AnswerCache()
        self.receipts = UsageReceipts.for_control(settings.data, settings.control_url)
        self.last_gc = 0.0
        self.threads = [threading.Thread(target=self.loop, args=(["INGEST"],), daemon=True, name="media")]
        self.threads.append(
            threading.Thread(target=self.loop, args=(["ASK"],), daemon=True, name="interactive")
        )
        self.threads += [
            threading.Thread(target=self.loop, args=(["ANALYZE", "GRADE"],), daemon=True, name=f"batch-{i}")
            for i in range(settings.model_workers)
        ]
        self.threads.append(threading.Thread(target=self.reconcile_usage, daemon=True, name="usage-replay"))

    def reconcile_usage(self):
        while not self.stop.is_set():
            try:
                self.receipts.replay(self.control, limit=8)
                stats = self.receipts.stats()
                for state in ("PENDING", "REVIEW"):
                    values = stats.get(state, {})
                    USAGE_RECEIPTS.labels(state).set(values.get("count", 0))
                    USAGE_RECEIPT_AGE.labels(state).set(values.get("oldest_seconds", 0))
            except Exception as error:  # noqa: BLE001 - preserve durable receipts and isolate maintenance
                log.warning("usage_replay_deferred type=%s", type(error).__name__)
            self.stop.wait(15)

    def start(self):
        for thread in self.threads:
            thread.start()

    def ingest(self, payload: dict, lease: Lease) -> dict:
        asset = payload["sources"][0]
        parser_version = fingerprint(self.settings)
        cache_key = hashlib.sha256(
            (payload["owner"] + asset["kind"] + asset["content_hash"] + parser_version).encode()
        ).hexdigest()
        directory = self.settings.data / "media" / cache_key
        directory.mkdir(parents=True, exist_ok=True)
        lock = FileLock(directory / "writer.lock")
        acquire(lock, lease)
        try:
            complete = directory / "raw.json"
            raw = None
            if complete.exists():
                try:
                    cached = json.loads(complete.read_text(encoding="utf-8"))
                    serialized = json.dumps(cached["spans"], ensure_ascii=False, sort_keys=True)
                    if cached["digest"] == hashlib.sha256(serialized.encode()).hexdigest():
                        raw = cached["spans"]
                except (ValueError, KeyError):
                    pass
            if raw is None:
                lease.progress("读取上传资料", 5)
                source = directory / "source.bin"
                with span("media.download", asset_id=asset.get("id", "")):
                    self.storage.download(payload["owner"], asset, source, lease.ensure)
                with span("media.parse", asset_id=asset.get("id", "")):
                    raw = self.parser.parse(source, asset, directory, lease)
                lease.ensure()
                serialized = json.dumps(raw, ensure_ascii=False, sort_keys=True)
                atomic_json(
                    complete, {"digest": hashlib.sha256(serialized.encode()).hexdigest(), "spans": raw}
                )
            else:
                lease.event("status", {"stage": "复用已有语音与画面解析", "progress": 60})
            # Also finish reclamation if an earlier worker stopped just after saving raw.json.
            cleanup_media(directory)
            corrections = payload.get("corrections", [])
            changes = {
                row["span_id"]: row["text_body"]
                for row in corrections
                if row.get("parser_fingerprint") == parser_version
            }
            if len(changes) != len(corrections):
                lease.event(
                    "warning", {"message": "解析配置已变化，历史人工纠正已保留，请核对新版本片段后重新纠正。"}
                )
            spans = [dict(span, text=changes.get(span["id"], span["text"])) for span in raw]
            lease.progress("建立课程检索索引", 72)
            backend = self.repo.index(payload["owner"], payload["course"], asset, spans, lease.ensure)
            lease.ensure()
            return {
                "spans": spans,
                "retrieval_backend": backend,
                "parser_fingerprint": parser_version,
                "embedding_model": self.settings.embedding_identity,
                "index_key": asset["index_key"],
                "visual_only": asset["kind"] == "VIDEO" and not spans,
            }
        finally:
            try:
                # Keep compact ASR/OCR checkpoints for retry, not reproducible media.
                # Still hold the writer lock: a reclaimed generation must not lose
                # its newly downloaded source to a stale worker's cleanup.
                cleanup_media(directory)
            finally:
                lock.release()

    def reason(self, payload: dict, job: dict, lease: Lease) -> dict:
        lease.progress("检索与整理视频证据", 20)
        if job["kind"] == "ASK" and not self.settings.answer_review_enabled:
            direct = direct_transcript(self.repo, payload)
            if direct is not None:
                lease.ensure()
                return direct
        model = ObservedModel(
            Model(self.settings, lease, self.model_gate, job["kind"] == "ASK", self.receipts)
        )
        chapters, coverage = [], {}
        skill = route(payload.get("mode", "ASK"), bool(payload.get("history")))
        if "map_all_sources" in skill.steps:
            chapters, coverage = prepare_chapters(
                self.repo,
                model,
                lease,
                payload,
                self.settings.data / "summaries",
                self.settings.skill_context_policy,
            )
            lease.ensure()
            result = compose_chapters(chapters, self.repo, payload)
            if result["answer_type"] != "insufficient":
                skill.validate(result)
            return attach_chapters(result, chapters, coverage)
        agent = Agent(
            self.repo,
            model,
            lease,
            payload,
            context_policy=self.settings.skill_context_policy,
            review_enabled=self.settings.answer_review_enabled,
            comparison_enabled=self.settings.comparison_evidence,
            evidence_groups_enabled=self.settings.evidence_groups,
            visual_reader=VisualReader(self.settings, self.storage, lease, payload)
            if job["kind"] == "ASK"
            else None,
        )
        agent.semantic_enabled = getattr(self.settings, 'semantic_review_enabled', False)
        plan_hash = hashlib.sha256(
            (
                SYSTEM
                + json.dumps(asdict(skill), sort_keys=True, ensure_ascii=False)
                + self.settings.skill_context_policy
                + "claim-recovery-v2" + str(agent.semantic_enabled)
                + json.dumps({key: payload.get(key) for key in (
                    "owner", "course", "sources", "question", "history", "mode"
                )}, sort_keys=True, ensure_ascii=False)
                + str(self.settings.answer_review_enabled)
                + str(self.settings.comparison_evidence)
                + COMPARISON_POLICY
                + ("adjacent-evidence-groups-v1" if self.settings.evidence_groups else "")
                + REVIEW_POLICY
                + VISUAL_POLICY
                + self.settings.deepseek_model
                + self.settings.llm_profile
            ).encode()
        ).hexdigest()
        thread = "job-v4-" + job["id"] + "-" + job["fingerprint"][:16] + "-" + plan_hash
        locks = self.settings.data / "locks"
        locks.mkdir(exist_ok=True)
        lock = FileLock(locks / (thread + ".lock"))
        acquire(lock, lease)
        try:
            with SqliteSaver.from_conn_string(str(self.settings.data / "graph.sqlite3")) as saver:
                graph = agent.build(saver)
                config = {"configurable": {"thread_id": thread}, "recursion_limit": 48}
                snapshot = graph.get_state(config)
                lease.ensure()
                if snapshot.values and snapshot.values.get("result") and not snapshot.next:
                    return (
                        attach_chapters(snapshot.values["result"], chapters, coverage)
                        if chapters
                        else snapshot.values["result"]
                    )
                history = [
                    {"role": row["role"], "body": row["body"][:200]} for row in payload.get("history", [])
                ][::-1][-4:]
                initial = {
                    "question": payload.get("question", "梳理课程主要知识点"),
                    "mode": "ASK" if job["kind"] == "ASK" else payload.get("mode", "NOTES"),
                    "history": history,
                    "rounds": 0,
                    "seen": {},
                    "cycle": [],
                    "result": {},
                }
                if snapshot.values and snapshot.next:
                    # Resume the persisted budget, including any spent repair attempts.
                    initial = None
                result = graph.invoke(initial, config=config, durability="sync")
                lease.ensure()
                return attach_chapters(result["result"], chapters, coverage) if chapters else result["result"]
        finally:
            lock.release()

    def execute(self, job: dict):
        traceparent = job_parent(job)
        with (
            Lease(self.control, job, self.identity) as lease,
            span(
                "worker." + job["kind"].lower(),
                parent=traceparent,
                job_id=job["id"],
                job_generation=job["generation"],
            ) as current,
        ):
            try:
                payload = json.loads(job["payload"])
                if job["kind"] == "INGEST":
                    payload["sources"][0]["index_key"] = job["index_key"]

                def publish(result):
                    lease.ensure()
                    with span("control.complete", job_id=job["id"], job_kind=job["kind"]):
                        publication = lease.credentials() | {"result": result}
                        if job["kind"] == "INGEST":
                            self.control.complete_ingest(job["id"], publication, lease.ensure)
                        else:
                            self.control.post(f"jobs/{job['id']}/complete", publication)

                if job["kind"] == "ASK" and self.settings.live_model_enabled:
                    hit = self.answers.run(
                        answer_key(payload, self.settings),
                        payload,
                        lease.ensure,
                        lambda: self.reason(payload, job, lease),
                        publish,
                    )
                    log.info("answer_reuse id=%s hit=%s", job["id"], hit)
                elif job["kind"] == "INGEST":
                    publish(self.ingest(payload, lease))
                else:
                    publish(self.reason(payload, job, lease))
                log.info("job_completed id=%s kind=%s", job["id"], job["kind"])
                TASKS.labels(job["kind"], "succeeded").inc()
                if job["kind"] == "INGEST" and time.monotonic() - self.last_gc > 3600:
                    try:
                        retained = self.control.post("index-references", {})["retained"]
                        removed = self.repo.prune_namespaces(retained, time.time() - 86400)
                        self.last_gc = time.monotonic()
                        log.info("index_gc removed=%s", removed)
                    except Exception as maintenance_error:  # noqa: BLE001 - maintenance must not fail an already published job
                        log.warning("index_gc_deferred type=%s", type(maintenance_error).__name__)
            except LeaseLost:
                TASKS.labels(job["kind"], "fenced").inc()
                log.info("job_fenced id=%s", job["id"])
            except Exception as error:  # noqa: BLE001 - isolate failed jobs and persist a sanitized failure
                current.set_attribute("error.type", type(error).__name__)
                TASKS.labels(job["kind"], "failed").inc()
                code = (
                    error.code
                    if isinstance(error, MediaInputError)
                    else "SOURCE_CHANGED"
                    if isinstance(error, SourceChanged)
                    else "MODEL_NOT_CONFIGURED"
                    if isinstance(error, ModelUnavailable)
                    else type(error).__name__.upper()[:60]
                )
                response = getattr(error, "response", None)
                if str(error).startswith("CHAPTER_VALIDATION_FAILED"):
                    code = "CHAPTER_VALIDATION_FAILED"
                elif response is not None:
                    code = f"HTTP_{response.status_code}"
                elif str(error) in {
                    "AGENT_ROUND_LIMIT",
                    "CONTEXT_BUDGET_EXCEEDED",
                    "MODEL_BUDGET_LIMIT",
                    "EMPTY_MODEL_RESPONSE",
                    "NO_ANALYSIS_EVIDENCE",
                    "MODEL_OUTPUT_LIMIT",
                    "MODEL_CONTROL_UNAVAILABLE",
                    "MODEL_STREAM_INTERRUPTED_AFTER_USAGE",
                    "MODEL_USAGE_INVALID",
                    "USAGE_RECEIPT_BACKLOG",
                    "ASR_CUDA_LIBRARIES_MISSING",
                    "ASR_CUDA_UNAVAILABLE",
                    "ASR_CUDA_RESOURCE_QUERY_FAILED",
                    "ASR_CUDA_MEMORY_HEADROOM",
                    "OCR_DML_RUNTIME_MISSING",
                    "OCR_DML_VERSION_MISMATCH",
                    "OCR_DML_PROVIDER_MISSING",
                    "OCR_DML_NOT_ACTIVE",
                    "OCR_DML_EXECUTION_FAILED",
                    "OCR_LOCAL_MODEL_MISSING",
                    "OCR_MODEL_METADATA_MISMATCH",
                    "OCR_PROCESS_MEMORY_LIMIT",
                    "OCR_PROCESS_LOG_LIMIT",
                    "OCR_PROCESS_TIMEOUT",
                    "OCR_PROCESS_EXITED",
                    "OCR_PROCESS_PROTOCOL",
                    "OCR_REQUEST_LIMIT",
                    "OCR_INPUT_LIMIT",
                    "OCR_RESULT_LIMIT",
                }:
                    code = str(error)
                frames = [
                    f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                    for frame in traceback.extract_tb(error.__traceback__)[-8:]
                ]
                log.warning("job_failed id=%s code=%s frames=%s", job["id"], code, " > ".join(frames))
                try:
                    self.control.post(f"jobs/{job['id']}/fail", lease.credentials() | {"code": code})
                except LeaseLost:
                    pass

    def loop(self, kinds):
        delay = 1.5
        while not self.stop.is_set():
            try:
                job = self.control.post("claim", {"worker": self.identity, "kinds": kinds})
                if job:
                    self.execute(job)
                    # Briefly anticipate a follow-up, then return to idle polling.
                    if kinds == ["ASK"]:
                        delay = 0.1
                    continue
            except Exception as error:  # noqa: BLE001 - process boundary logs failures and retries polling
                delay = 1.5
                log.warning("worker_poll_failed type=%s", type(error).__name__)
            self.stop.wait(delay)
            delay = min(1.5, delay * 2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    worker = Worker(load())
    try:
        worker.start()
        while not worker.stop.wait(1):
            pass
    except KeyboardInterrupt:
        worker.stop.set()

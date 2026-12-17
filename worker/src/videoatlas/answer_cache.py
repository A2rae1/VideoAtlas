"""Single-flight for identical ASK jobs in one worker; publication remains per job."""

import hashlib
import json
import threading
import time
from collections import OrderedDict


def answer_key(payload, settings):
    # The history tool can read beyond the four messages in the initial prompt.
    context = {k: v for k, v in payload.items() if k != "traceparent"}
    policy = (
        settings.deepseek_model,
        settings.llm_profile,
        settings.live_model_enabled,
        settings.embedding_identity,
        settings.skill_context_policy,
        settings.answer_review_enabled,
        getattr(settings, 'semantic_review_enabled', False),
        settings.comparison_evidence,
        settings.evidence_groups,
    )
    # Code, prompts and skill definitions are process-local and never persisted in this cache.
    return hashlib.sha256(json.dumps([context, policy], sort_keys=True).encode()).digest()


def cacheable_bytes(result, payload):
    citations = result.get("citations")
    if result.get("answer_type") != "grounded" or not isinstance(citations, list) or not citations:
        return None
    # Visual evidence is registered against a job, not just an asset revision.
    # ASK never needs to reuse a chapter tree with its own nested citations.
    if "chapters" in result:
        return None
    scope = {(s["id"], s["revision"]) for s in payload["sources"]}
    if not all(
        isinstance(c, dict)
        and c.get("source") != "VISUAL"
        and "frame_id" not in c
        and isinstance(c.get("asset_id"), str)
        and type(c.get("revision")) is int
        and (c["asset_id"], c["revision"]) in scope
        and bool(c.get("span_id"))
        and bool(c.get("quote"))
        for c in citations
    ):
        return None
    try:
        raw = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        return None
    return raw if len(raw) <= 65536 else None


class AnswerCache:
    def __init__(self, limit=128, ttl=300):
        self.limit = limit
        self.ttl = ttl
        self.entries = OrderedDict()
        self.busy = set()
        self.condition = threading.Condition()

    def run(self, key, payload, ensure, compute, publish):
        with self.condition:
            while key in self.busy:
                ensure()
                self.condition.wait(0.25)
            ensure()
            entry = self.entries.pop(key, None)
            if entry and entry[0] > time.monotonic():
                self.entries[key] = entry
            else:
                entry = None
                self.busy.add(key)
        if entry:
            publish(json.loads(entry[1]))
            return True
        try:
            result = compute()
            raw = cacheable_bytes(result, payload)
            ensure()
            publish(result)
            if raw is not None:
                with self.condition:
                    self.entries[key] = (time.monotonic() + self.ttl, raw)
                    while len(self.entries) > self.limit:
                        self.entries.popitem(last=False)
            return False
        finally:
            with self.condition:
                self.busy.remove(key)
                self.condition.notify_all()

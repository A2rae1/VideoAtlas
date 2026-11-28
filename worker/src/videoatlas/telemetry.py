"""Metadata-only OTel SDK traces and bounded-cardinality process metrics."""

import json
import threading
from contextlib import contextmanager
from pathlib import Path

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from prometheus_client import Counter, Gauge, Histogram

TASKS = Counter("videoatlas_worker_tasks", "Worker terminal outcomes", ["kind", "outcome"])
USAGE_RECEIPTS = Gauge(
    "videoatlas_usage_receipts", "Durable accounting receipts awaiting resolution", ["state"]
)
USAGE_RECEIPT_AGE = Gauge("videoatlas_usage_receipt_oldest_seconds", "Oldest retained receipt age", ["state"])
MODEL_LATENCY = Histogram(
    "videoatlas_model_call_seconds", "Model chat latency", buckets=(0.5, 1, 2, 5, 10, 20, 40, 90)
)
_provider = None
_tracer = trace.get_tracer("videoatlas-worker")
_propagator = TraceContextTextMapPropagator()


class FileExporter(SpanExporter):
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def export(self, spans):
        try:
            lines = [json.dumps(json.loads(span.to_json()), ensure_ascii=False) for span in spans]
            with self.lock, self.path.open("a", encoding="utf-8") as output:
                output.write("\n".join(lines) + "\n")
            return SpanExportResult.SUCCESS
        except OSError:
            return SpanExportResult.FAILURE


def configure(data: Path):
    global _provider, _tracer
    if _provider is None:
        _provider = TracerProvider(
            resource=Resource({"service.name": "videoatlas-worker", "service.version": "0.1.0"})
        )
        _provider.add_span_processor(SimpleSpanProcessor(FileExporter(data / "traces.jsonl")))
        _tracer = _provider.get_tracer("videoatlas-worker", "0.1.0")


def headers():
    carrier = {}
    _propagator.inject(carrier)
    return carrier


def job_parent(job):
    if job.get("dispatch_traceparent"):
        return job["dispatch_traceparent"]
    try:
        return json.loads(job["payload"]).get("traceparent")
    except (ValueError, TypeError, AttributeError):
        return None


@contextmanager
def span(name, parent=None, **attributes):
    context = _propagator.extract({"traceparent": parent}) if parent else None
    with _tracer.start_as_current_span(
        name, context=context, record_exception=False, set_status_on_exception=False
    ) as current:
        for key, value in attributes.items():
            current.set_attribute(key.replace("_", "."), value)
        try:
            yield current
        except Exception as error:
            current.set_attribute("error.type", type(error).__name__)
            current.set_status(trace.Status(trace.StatusCode.ERROR))
            raise


class ObservedModel:
    def __init__(self, model):
        self.model = model
        self.settings = model.settings

    def chat(self, *args, **kwargs):
        with MODEL_LATENCY.time(), span("llm.chat", model=self.settings.deepseek_model) as current:
            result = self.model.chat(*args, **kwargs)
            current.set_attribute("llm.tool_calls", len(result.get("tool_calls", [])))
            current.set_attribute("llm.response_characters", len(result.get("content") or ""))
            return result


class ObservedRepository:
    def __init__(self, repository):
        self.repository = repository

    def __getattr__(self, name):
        method = getattr(self.repository, name)
        if name not in {"search", "read", "scoped", "index", "timeline"}:
            return method

        def invoke(*args, **kwargs):
            with span("evidence." + name) as current:
                result = method(*args, **kwargs)
                if isinstance(result, list):
                    current.set_attribute("evidence.result_count", len(result))
                return result

        return invoke

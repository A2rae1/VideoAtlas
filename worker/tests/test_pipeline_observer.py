"""The timing observer must not count reset events as a first answer token."""

import importlib.util
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/benchmark_pipeline_http.py"
SPEC = importlib.util.spec_from_file_location("pipeline_observer", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_sse_parser_preserves_reset_draft_and_terminal_without_inventing_tokens():
    events = []
    MODULE.parse_sse(
        iter(
            [
                "event:token",
                'data:{"reset":true,"text":""}',
                "",
                "event:tool",
                'data:{"name":"search_evidence"}',
                "",
                "event:token",
                'data:{"text":"hello"}',
                "",
                "event:complete",
                'data:{"state":"SUCCEEDED"}',
                "",
            ]
        ),
        time.perf_counter(),
        events,
    )
    text = [e for e in events if e["kind"] == "token" and e["body"].get("text")]
    assert len(text) == 1 and text[0]["body"]["text"] == "hello"
    assert events[-1]["kind"] == "complete"
    assert all(e["seconds"] >= 0 for e in events)


def test_messaging_and_worker_span_formats_have_same_duration_units():
    assert MODULE.trace_seconds(dict(start_unix_nano=1_000_000_000, end_unix_nano=1_125_000_000)) == 0.125
    assert (
        MODULE.trace_seconds(
            dict(
                start_time="2026-11-24T00:00:00.000000+00:00",
                end_time="2026-11-24T00:00:00.125000+00:00",
            )
        )
        == 0.125
    )


@pytest.mark.parametrize("floor", ["NaN", "Infinity", "-1", "301"])
def test_invalid_budget_is_rejected_before_services_or_paid_requests(monkeypatch, floor):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    monkeypatch.setattr(
        "sys.argv",
        [
            str(SCRIPT),
            "missing.mp4",
            "out.json",
            "--streaming",
            "true",
            "--live",
            "--budget-floor-cny",
            floor,
        ],
    )
    with pytest.raises(ValueError, match="Invalid bounded budget"):
        MODULE.main()

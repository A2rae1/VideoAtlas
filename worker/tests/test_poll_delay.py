from unittest.mock import Mock, call

import pytest

from videoatlas.worker import Worker


@pytest.mark.parametrize(
    "kind,after_job,expected",
    [
        ("ASK", None, [0.1, 0.2, 0.4, 0.8, 1.5, 1.5]),
        ("INGEST", None, [1.5, 1.5]),
        ("ASK", TimeoutError(), [1.5, 1.5]),
    ],
)
def test_followup_window(kind, after_job, expected):
    worker = Mock()
    worker.stop.is_set.side_effect = [False] * (2 + len(expected)) + [True]
    worker.control.post.side_effect = [None, {"kind": kind}, after_job] + [None] * (len(expected) - 1)
    Worker.loop(worker, [kind])
    assert worker.stop.wait.call_args_list == [call(1.5), *map(call, expected)]
    worker.execute.assert_called_once_with({"kind": kind})

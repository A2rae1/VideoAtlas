import json

import pytest

from videoatlas import files


def busy():
    error = PermissionError("Windows sharing violation")
    error.winerror = 32
    return error


def test_transient_windows_reader_does_not_abort_checkpoint_or_expose_partial_json(tmp_path, monkeypatch):
    target = tmp_path / "checkpoint.json"
    target.write_text('{"old":true}', "utf-8")
    replace = files.os.replace
    attempts, delays = [], []

    def occupied(source, dest):
        attempts.append(1)
        assert json.loads(target.read_text("utf-8")) == {"old": True}
        if len(attempts) <= 3:
            raise busy()
        replace(source, dest)

    monkeypatch.setattr(files.os, "replace", occupied)
    monkeypatch.setattr(files.time, "sleep", delays.append)
    files.atomic_json(target, {"new": [1, 2, 3]})
    assert json.loads(target.read_text("utf-8")) == {"new": [1, 2, 3]}
    assert len(attempts) == 4 and sum(delays) <= 0.81
    assert not list(tmp_path.glob("*.tmp"))


def test_persistent_lock_preserves_previous_checkpoint_with_bounded_wait(tmp_path, monkeypatch):
    target = tmp_path / "checkpoint.json"
    target.write_text('{"old":true}', "utf-8")
    delays = []
    monkeypatch.setattr(files.os, "replace", lambda *args: (_ for _ in ()).throw(busy()))
    monkeypatch.setattr(files.time, "sleep", delays.append)
    with pytest.raises(PermissionError):
        files.atomic_json(target, {"new": True})
    assert json.loads(target.read_text("utf-8")) == {"old": True}
    assert len(delays) == 7 and sum(delays) <= 0.81
    assert not list(tmp_path.glob("*.tmp"))


def test_other_permission_failures_are_not_hidden_or_retried(tmp_path, monkeypatch):
    def denied(*args):
        raise PermissionError("real filesystem permission error")

    monkeypatch.setattr(files.os, "replace", denied)
    monkeypatch.setattr(files.time, "sleep", lambda *args: pytest.fail("must fail immediately"))
    with pytest.raises(PermissionError):
        files.atomic_json(tmp_path / "checkpoint.json", {"new": True})

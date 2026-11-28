"""A disappearing atomic checkpoint must not terminate the resource sampler."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/benchmark_media_stages.py"
SPEC = importlib.util.spec_from_file_location("benchmark_media_observer", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_nested_regular_files_are_counted_without_directory_sizes(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub/one").write_bytes(b"123")
    (tmp_path / "two").write_bytes(b"45")
    assert MODULE.directory_bytes(tmp_path) == 5


def test_renamed_checkpoint_after_enumeration_does_not_kill_sampling(tmp_path, monkeypatch):
    checkpoint = tmp_path / "checkpoint.tmp"
    checkpoint.write_bytes(b"temporary")
    (tmp_path / "permanent").write_bytes(b"123")
    original = Path.stat

    def disappeared(path, *args, **kwargs):
        if path == checkpoint:
            raise FileNotFoundError("promoted to final name after directory enumeration")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", disappeared)
    assert MODULE.directory_bytes(tmp_path) == 3


def test_permission_failure_is_not_silently_treated_as_empty_data(tmp_path, monkeypatch):
    checkpoint = tmp_path / "private"
    checkpoint.write_bytes(b"123")
    original = Path.stat

    def forbidden(path, *args, **kwargs):
        if path == checkpoint:
            raise PermissionError("not an atomic-rename race")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", forbidden)
    with pytest.raises(PermissionError):
        MODULE.directory_bytes(tmp_path)

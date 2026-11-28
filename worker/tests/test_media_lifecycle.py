import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from filelock import FileLock

from videoatlas import media
from videoatlas.config import Settings
from videoatlas.control import LeaseLost
from videoatlas.media import MediaInputError, MediaParser
from videoatlas.worker import Worker


def harness(tmp_path, parse):
    worker = object.__new__(Worker)
    worker.settings = Settings(_env_file=None, data=tmp_path)
    worker.parser = SimpleNamespace(parse=parse)

    def download(owner, asset, target, ensure):
        ensure()
        target.write_bytes(b"invalid media" * 100)

    worker.storage = SimpleNamespace(download=download)
    worker.repo = SimpleNamespace(index=lambda *args: "test-index")
    lease = SimpleNamespace(ensure=lambda: None, event=lambda *args: None, progress=lambda *args: None)
    payload = {
        "owner": "alice",
        "course": "course",
        "sources": [{"kind": "VIDEO", "content_hash": "a" * 64, "index_key": "index"}],
    }
    return worker, payload, lease


@pytest.mark.parametrize("failure", [MediaInputError("INVALID_VIDEO", "bad"), LeaseLost("cancelled")])
def test_failure_and_cancellation_remove_transient_media_but_preserve_resume(tmp_path, failure):
    def parse(source, asset, directory, lease):
        (directory / "frames").mkdir()
        for path in [
            directory / "audio.wav",
            directory / "audio.part.wav",
            directory / "frames/scene-0001.png",
            directory / "page-1.png",
        ]:
            path.write_bytes(b"transient")
        (directory / "asr-progress.json").write_text('[{"text":"completed speech"}]')
        (directory / "ocr-progress.json").write_text('{"frame":"completed OCR"}')
        raise failure

    worker, payload, lease = harness(tmp_path, parse)
    with pytest.raises(type(failure)) as actual:
        worker.ingest(payload, lease)
    assert actual.value is failure
    directory = next((tmp_path / "media").iterdir())
    assert sorted(p.name for p in directory.rglob("*") if p.is_file() and p.name != "writer.lock") == [
        "asr-progress.json",
        "ocr-progress.json",
    ]
    # Cleanup runs before releasing ownership; subsequent generations can acquire.
    with FileLock(directory / "writer.lock", timeout=0.1):
        pass


def test_retry_reuses_small_checkpoints_and_completed_cache_avoids_download(tmp_path):
    calls = []

    def parse(source, asset, directory, lease):
        calls.append(True)
        checkpoint = directory / "asr-progress.json"
        if len(calls) == 1:
            checkpoint.write_text('[{"text":"preserved"}]')
            raise TimeoutError("interrupted")
        assert json.loads(checkpoint.read_text())[0]["text"] == "preserved"
        return [{"id": "a0", "text": "preserved", "source": "ASR", "start_ms": 0, "end_ms": 5}]

    worker, payload, lease = harness(tmp_path, parse)
    with pytest.raises(TimeoutError):
        worker.ingest(payload, lease)
    expected = worker.ingest(payload, lease)
    worker.storage.download = lambda *args: pytest.fail("completed cache downloaded again")
    assert worker.ingest(payload, lease) == expected
    assert len(calls) == 2
    assert not list((tmp_path / "media").rglob("source.bin"))


def test_cleanup_failure_preserves_original_exception_and_releases_lock(tmp_path, monkeypatch):
    original = RuntimeError("original parser failure")

    def parse(*args):
        raise original

    worker, payload, lease = harness(tmp_path, parse)
    unlink = Path.unlink

    def occupied(path, *args, **kwargs):
        if path.name == "source.bin":
            raise PermissionError("busy")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", occupied)
    with pytest.raises(RuntimeError) as actual:
        worker.ingest(payload, lease)
    assert actual.value is original
    with FileLock(next((tmp_path / "media").iterdir()) / "writer.lock", timeout=0.1):
        pass


def test_index_failure_can_retry_from_completed_parse_without_retaining_large_media(tmp_path):
    def parse(source, asset, directory, lease):
        (directory / "audio.wav").write_bytes(b"decoded audio")
        return [{"id": "a0", "text": "done", "source": "ASR"}]

    worker, payload, lease = harness(tmp_path, parse)

    def failed_index(*args):
        assert not list((tmp_path / "media").rglob("source.bin"))
        assert not list((tmp_path / "media").rglob("audio.wav"))
        raise ConnectionError("index unavailable")

    worker.repo.index = failed_index
    with pytest.raises(ConnectionError):
        worker.ingest(payload, lease)
    worker.storage.download = lambda *args: pytest.fail("index retry downloaded again")
    worker.parser.parse = lambda *args: pytest.fail("index retry parsed again")
    worker.repo.index = lambda *args: "recovered"
    assert worker.ingest(payload, lease)["retrieval_backend"] == "recovered"


def test_real_ffprobe_rejects_malformed_video_with_actionable_code(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"not a valid video" * 1024)
    parser = MediaParser(Settings(_env_file=None, data=tmp_path))
    lease = SimpleNamespace(ensure=lambda: None)
    with pytest.raises(MediaInputError) as failure:
        parser.video(source, tmp_path, lease)
    assert failure.value.code == "INVALID_VIDEO"
    assert isinstance(failure.value.__cause__, media.MediaProcessError)


@pytest.mark.parametrize(
    "failure", [TimeoutError("timed out"), LeaseLost("lease lost"), FileNotFoundError("ffprobe missing")]
)
def test_environment_timeout_and_cancellation_are_not_mislabeled_bad_video(tmp_path, monkeypatch, failure):
    def fail(*args):
        raise failure

    monkeypatch.setattr(media, "run_process", fail)
    with pytest.raises(type(failure)) as actual:
        MediaParser(Settings(_env_file=None)).video(
            tmp_path / "input", tmp_path, SimpleNamespace(ensure=lambda: None)
        )
    assert actual.value is failure

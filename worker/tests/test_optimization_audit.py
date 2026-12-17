"""Current-limit diagnostics; fake providers plus one real FFmpeg probe, no paid calls."""

import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest

from videoatlas import media
from videoatlas.config import Settings
from videoatlas.llm import Model
from videoatlas.media import MediaParser
from videoatlas.model_gate import ModelGate
from videoatlas.repository import Repository
from videoatlas.summarize import prepare


def test_frame_pipeline_can_finish_while_audio_is_running(tmp_path, monkeypatch):
    parser = MediaParser(Settings(_env_file=None, data=tmp_path))
    audio_started, release, frames_done = threading.Event(), threading.Event(), threading.Event()
    steps = []

    def process(args, ensure, *unused):
        if "-show_entries" in args:
            return json.dumps(
                {"format": {"duration": 1800}, "streams": [{"codec_type": "audio"}, {"codec_type": "video"}]}
            )
        steps.append("frame_decode")
        return ""

    def audio(*args):
        steps.append("audio_started")
        audio_started.set()
        assert release.wait(3)
        steps.append("audio_finished")
        return [{"id": "a0", "text": "audit", "start_ms": 0}]

    monkeypatch.setattr(media, "run_process", process)
    monkeypatch.setattr(parser, "audio", audio)

    def frames(*args):
        steps.append("frames_finished")
        frames_done.set()
        return [{"id": "o0", "text": "preview", "start_ms": 0}]

    monkeypatch.setattr(parser, "frames", frames)
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *args: None)
    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(parser.video, tmp_path / "not-a-real-video", tmp_path, lease)
        try:
            assert audio_started.wait(2)
            assert frames_done.wait(2)
            assert not future.done()
        finally:
            release.set()
        assert future.result(timeout=2)
    assert steps.index("frames_finished") < steps.index("audio_finished")
    print("FIX V-MEDIA frame extraction completes before blocked audio returns")


def test_interactive_model_call_runs_between_batch_calls_without_raising_concurrency():
    gate = ModelGate(1)
    first, release = threading.Event(), threading.Event()
    order = []

    def batch():
        for i in range(4):
            with gate.slot(False, lambda: None):
                order.append("batch")
                if i == 0:
                    first.set()
                    assert release.wait(3)

    def ask():
        with gate.slot(True, lambda: None):
            order.append("ask")
            assert gate.active == 1

    with ThreadPoolExecutor(2) as pool:
        background = pool.submit(batch)
        assert first.wait(2)
        interactive = pool.submit(ask)
        deadline = time.monotonic() + 2
        while gate.interactive_waiting != 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert gate.interactive_waiting == 1
        release.set()
        background.result(timeout=3)
        interactive.result(timeout=3)
    assert order[:2] == ["batch", "ask"]
    assert gate.active == 0
    print("FIX V-LANE ASK runs after first batch call; concurrency remains one")


def test_same_content_reuses_vectors_and_gc_keeps_published_generation(tmp_path, monkeypatch):
    repository = Repository(Settings(_env_file=None, data=tmp_path))
    embedded = []

    def embed(texts, **kwargs):
        embedded.extend(texts)
        return iter([np.array([1.0, 0.0]) for _ in texts])

    repository._embedding = SimpleNamespace(embed=embed)
    monkeypatch.setattr(repository, "_publish_vectors", lambda rows: None)
    span = {"id": "s1", "text": "unchanged content"}
    for generation in ["one", "two", "three"]:
        repository.index(
            "owner", "course", {"id": "v", "name": "v", "revision": 1, "index_key": generation}, [span]
        )
    with repository.connect() as db:
        count = db.execute("SELECT COUNT(*) FROM span").fetchone()[0]
    assert len(embedded) == 1
    assert count == 3
    assert len(repository.scoped("owner", "course", [{"id": "v", "revision": 1, "index_key": "three"}])) == 1
    monkeypatch.setattr(repository, "delete_remote_namespace", lambda row: None)
    with repository.connect() as db:
        db.execute("UPDATE index_namespace SET created=0")
    retained = [{"owner": "owner", "asset": "v", "revision": 1, "index_key": "three"}]
    assert repository.prune_namespaces(retained, time.time() - 86400) == 2
    assert repository.scoped("owner", "course", [{"id": "v", "revision": 1, "index_key": "one"}]) == []
    assert len(repository.scoped("owner", "course", [{"id": "v", "revision": 1, "index_key": "three"}])) == 1
    print("FIX V-CACHE unchanged text embedded once; GC removes only two unreferenced namespaces")


def test_vector_cache_never_reuses_another_owner_or_model_revision(tmp_path, monkeypatch):
    repository = Repository(Settings(_env_file=None, data=tmp_path))
    encoded = []

    def embed(texts, **kwargs):
        encoded.extend(texts)
        return iter(np.array([1.0, 0.0]) for _ in texts)

    repository._embedding = SimpleNamespace(embed=embed)
    monkeypatch.setattr(repository, "_publish_vectors", lambda rows: None)
    source = {"id": "v", "name": "v", "revision": 1, "index_key": "one"}
    spans = [{"id": "s1", "text": "same text"}]
    repository.index("alice", "c", source, spans)
    repository.index("alice", "c", source | {"index_key": "two"}, spans)
    repository.index("bob", "c", source, spans)
    repository.settings.embedding_revision = "2"
    repository.index("alice", "c", source | {"index_key": "three"}, spans)
    assert len(encoded) == 3


def test_length_batches_keep_vector_order_with_mixed_cache_hits(tmp_path):
    repository = Repository(Settings(_env_file=None, data=tmp_path))
    batches = []

    def embed(texts, **kwargs):
        batches.append(list(texts))
        return iter(np.array([len(text), ord(text[0])], dtype=float) for text in texts)

    repository._embedding = SimpleNamespace(embed=embed)
    warm = "cached"
    repository.document_vectors("alice", [warm], lambda: None)
    texts = ["a" * size for size in range(30, 0, -1)] + [warm, "bbbbbb", "a" * 20]
    result = repository.document_vectors("alice", texts, lambda: None)
    assert result == [[len(text), ord(text[0])] for text in texts]
    assert len(batches) == 4
    assert max(map(len, batches[1])) < min(map(len, batches[-1]))
    assert sum(batch.count(warm) for batch in batches) == 1
    assert sum(batch.count("a" * 20) for batch in batches) == 1


def test_gc_remote_failure_preserves_local_namespace_for_retry(tmp_path, monkeypatch):
    repository = Repository(Settings(_env_file=None, data=tmp_path))
    repository._embedding = SimpleNamespace(
        embed=lambda texts, **kwargs: iter(np.array([1.0, 0.0]) for _ in texts)
    )
    monkeypatch.setattr(repository, "_publish_vectors", lambda rows: None)
    repository.index(
        "alice",
        "c",
        {"id": "v", "name": "v", "revision": 1, "index_key": "orphan"},
        [{"id": "s1", "text": "retained on failure"}],
    )
    with repository.connect() as db:
        db.execute("UPDATE index_namespace SET created=0")

    def unavailable(row):
        raise ConnectionError("controlled remote outage")

    monkeypatch.setattr(repository, "delete_remote_namespace", unavailable)
    with pytest.raises(ConnectionError):
        repository.prune_namespaces([], time.time() - 86400)
    assert len(repository.scoped("alice", "c", [{"id": "v", "revision": 1, "index_key": "orphan"}])) == 1


def test_large_summary_batch_is_not_misreported_as_context_overflow(tmp_path):
    rows = [
        {
            "id": str(i),
            "key": str(i),
            "asset_id": "v",
            "asset_name": "course",
            "revision": 1,
            "start_ms": i * 1000,
            "text": "知" * 1200 + str(i),
        }
        for i in range(3)
    ]
    # Each row has 1201 chars: batching packs the first two, not all three.
    # Use two 1600-char rows + one 300-char row to form a near-3600-char batch.
    for row, length in zip(rows, [1600, 1600, 300], strict=True):
        row["text"] = "知" * (length - 1) + row["id"]
    repository = SimpleNamespace(scoped=lambda *args: [{"body": json.dumps(row)} for row in rows])
    reserved = []

    class ProviderBoundaryReached(RuntimeError):
        pass

    def reserve(*args):
        reserved.append(args)
        raise ProviderBoundaryReached("offline sentinel: no provider contacted")

    lease = SimpleNamespace(
        ensure=lambda: None,
        credentials=lambda: {"worker": "test", "generation": 1},
        progress=lambda *args: None,
        control=SimpleNamespace(post=reserve),
        job={"id": "audit"},
    )
    model = Model(
        Settings(_env_file=None, live_model_enabled=True, deepseek_api_key="audit-placeholder"), lease
    )
    payload = {
        "owner": "a",
        "course": "c",
        "sources": [{"id": "v", "revision": 1}],
        "question": "问" * 2000,
        "mode": "NOTES",
    }
    with pytest.raises(ProviderBoundaryReached):
        prepare(repository, model, lease, payload, tmp_path / "summaries")
    assert len(reserved) == 1
    print("AUDIT CONTROL 2000-char Chinese goal + 3500-char batch fits context guard; no overflow finding")


def test_real_audio_only_mp4_is_rejected_before_audio_model_starts(tmp_path, monkeypatch):
    source = tmp_path / "audio-only.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    parser = MediaParser(Settings(_env_file=None, data=tmp_path))
    audio = []

    def decoded(*args):
        audio.append(True)
        return [{"id": "a1", "text": "controlled transcript", "start_ms": 0}]

    monkeypatch.setattr(parser, "audio", decoded)
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *args: None)
    with pytest.raises(ValueError, match="NO_VIDEO_STREAM"):
        parser.video(source, tmp_path, lease)
    assert audio == []
    print("FIX V-FORMAT audio-only MP4 rejected before ASR")


def test_new_generation_replays_the_audio_checkpoint_before_transcribing(tmp_path):
    saved = {"id": "a00000", "text": "已有的语音证据", "start_ms": 0, "end_ms": 2000, "source": "ASR"}
    (tmp_path / "audio.wav").write_bytes(b"fixture" * 8)
    partial = saved | {"id": "a00001", "text": "未完成窗口", "start_ms": 2120, "end_ms": 2300}
    (tmp_path / "asr-progress.json").write_text(
        json.dumps({"spans": [saved, partial], "restart_frame": 210, "committed": 1, "language": "zh"}),
        encoding="utf-8",
    )
    previews = []

    def resume(_, **options):
        assert previews == [saved]
        assert options["clip_timestamps"] == "2.1"
        assert options["language"] == "zh"
        return iter([SimpleNamespace(start=2.12, end=3.0, text="接着识别", seek=210)]), SimpleNamespace(
            language="zh"
        )

    parser = MediaParser(Settings(_env_file=None, data=tmp_path))
    parser._asr = SimpleNamespace(transcribe=resume, frames_per_second=100)
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *_: None, preview=previews.extend)
    result = parser.audio(tmp_path / "video.bin", tmp_path, lease, 4)

    assert result == previews
    assert [span["id"] for span in result] == ["a00000", "a00001"]
    assert result[-1]["text"] == "接着识别"
    parser._asr = SimpleNamespace(
        transcribe=lambda *_: pytest.fail("a complete audio checkpoint must not run inference")
    )
    assert parser.audio(tmp_path / "video.bin", tmp_path, lease, 4) == result


def test_audio_progress_uses_bounded_checkpoint_writes_and_saves_the_tail(tmp_path, monkeypatch):
    (tmp_path / "audio.wav").write_bytes(b"fixture" * 8)
    writes, previews = [], []
    save = media.atomic_json

    def counted_save(path, spans):
        writes.append(len(spans["spans"]))
        save(path, spans)

    def preview(spans):
        previews.extend(spans)
        checkpoint = json.loads((tmp_path / "asr-progress.json").read_text(encoding="utf-8"))
        assert checkpoint["spans"] == previews

    monkeypatch.setattr(media, "atomic_json", counted_save)
    monkeypatch.setattr(media.time, "monotonic", lambda: 1.0)
    segments = [SimpleNamespace(start=i, end=i + 1, text=f"第{i}句", seek=(i // 4) * 400) for i in range(33)]
    parser = MediaParser(Settings(_env_file=None, data=tmp_path))
    parser._asr = SimpleNamespace(
        transcribe=lambda *_, **__: (iter(segments), SimpleNamespace(language="zh"))
    )
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *_: None, preview=preview)
    result = parser.audio(tmp_path / "video.bin", tmp_path, lease, 33)

    assert result == previews
    assert writes[0] == 1 and writes[-1] == 33
    assert max(right - left for left, right in zip(writes, writes[1:], strict=False)) <= 8
    assert len(writes) <= 6

from types import SimpleNamespace

import pytest

from videoatlas import media
from videoatlas.config import Settings
from videoatlas.media import MediaParser
from videoatlas.repository import Repository


def test_valid_video_without_audio_or_ocr_does_not_invent_a_transcript(tmp_path, monkeypatch):
    parser = MediaParser(Settings(_env_file=None, data=tmp_path))
    monkeypatch.setattr(
        media,
        "run_process",
        lambda *args: (
            '{"format":{"duration":"5"},"streams":[{"codec_type":"video","width":640,"height":360}]}'
        ),
    )
    parser.frames = lambda *args: []
    parser.audio = lambda *args: pytest.fail("Video has no audio track")
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *args: None)
    assert parser.video(tmp_path / "source", tmp_path, lease) == []


def test_empty_video_namespace_has_visual_coverage_without_embedding_or_fake_text(tmp_path, monkeypatch):
    repo = Repository(Settings(_env_file=None, data=tmp_path))
    monkeypatch.setattr(repo, "load_embedding", lambda: pytest.fail("Empty text loaded embedding weights"))
    monkeypatch.setattr(repo, "_publish_vectors", lambda *args: pytest.fail("Published empty remote vectors"))
    source = {"id": "v", "kind": "VIDEO", "revision": 1, "index_key": "visual"}
    assert repo.index("alice", "course", source, []) == "visual-only"
    assert repo.scoped("alice", "course", [source]) == []
    assert repo.search("alice", "course", [source], "what is visible") == []
    assert repo.coverage("alice", "course", [source])["assets"] == [
        {
            "asset_id": "v",
            "revision": 1,
            "channels": {},
            "indexed_spans": 0,
            "visual_inspection_available": True,
        }
    ]
    assert repo.coverage("bob", "course", [source])["assets"] == []
    assert repo.coverage("alice", "other-course", [source])["assets"] == []
    assert repo.coverage("alice", "course", [source | {"index_key": "unpublished"}])["assets"] == []
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM index_namespace").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM remote_manifest").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM embedding_cache").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["PDF", "SUBTITLE"])
def test_empty_nonvideo_still_rejected(tmp_path, kind):
    repo = Repository(Settings(_env_file=None, data=tmp_path))
    with pytest.raises(ValueError, match="Only validated videos"):
        repo.index("alice", "course", {"kind": kind}, [])


def test_scoped_empty_search_does_not_embed_queries_or_disclose_other_owner_rows(tmp_path, monkeypatch):
    repo = Repository(Settings(_env_file=None, data=tmp_path))
    repo._embedding = SimpleNamespace(
        embed=lambda texts, **kwargs: iter([SimpleNamespace(tolist=lambda: [1.0, 0.0]) for _ in texts])
    )
    monkeypatch.setattr(repo, "_publish_vectors", lambda *args: None)
    source = {"id": "v", "name": "video", "kind": "VIDEO", "revision": 1, "index_key": "one"}
    repo.index("alice", "course", source, [{"id": "s", "text": "private"}])
    monkeypatch.setattr(repo, "embed", lambda *args: pytest.fail("Empty scope reached embedding"))
    assert repo.search("bob", "course", [source], "private") == []
    assert repo.search("alice", "course", [source | {"index_key": "another"}], "private") == []


def test_reused_text_vectors_do_not_eagerly_reload_embedding_weights(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data=tmp_path)
    first = Repository(settings)
    first._embedding = SimpleNamespace(
        embed=lambda texts, **kwargs: iter([SimpleNamespace(tolist=lambda: [1.0, 0.0]) for _ in texts])
    )
    monkeypatch.setattr(first, "_publish_vectors", lambda *args: None)
    source = {"id": "v", "name": "video", "kind": "VIDEO", "revision": 1, "index_key": "one"}
    spans = [{"id": "s", "text": "same text"}]
    first.index("alice", "course", source, spans)
    restarted = Repository(settings)
    monkeypatch.setattr(restarted, "load_embedding", lambda: pytest.fail("Cached vectors need no model load"))
    monkeypatch.setattr(restarted, "_publish_vectors", lambda *args: None)
    restarted.index("alice", "course", source | {"index_key": "two"}, spans)
    assert len(restarted.scoped("alice", "course", [source | {"index_key": "two"}])) == 1

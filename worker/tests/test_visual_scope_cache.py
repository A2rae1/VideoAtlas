import base64
import hashlib
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from videoatlas.agent import Agent, abstention, frame_only_question
from videoatlas.config import Settings
from videoatlas.visual import VisualReader


def test_single_frame_refusal_never_runs_global_coverage_or_requests_the_same_time_again():
    agent = Agent(None, None, SimpleNamespace(ensure=lambda: None), {})
    agent.coverage_retry = lambda *_: pytest.fail("must not search other moments")
    for question in ["仅看00:14这一帧，能确认设备吗", "仅查看00:00的画面能看到什么"]:
        answer = {"answer": "无法确认", "answer_type": "insufficient", "citations": []}
        assert (
            agent.recover({"question": question, "mode": "ASK", "rounds": 2, "result": answer})["result"]
            == answer
        )
        assert "请指定相关视频时间段" not in abstention(question)
        assert frame_only_question(question)
    assert not frame_only_question("00:14的语音说了什么")
    assert not frame_only_question("00:14的画面与旁白分别说明什么")
    assert frame_only_question("仅查看00:14的原始画面，不要用旁白")
    assert not frame_only_question("只从00:14的语音描述画面内容")


def test_only_pixels_at_requested_moment_can_ground_a_frame_question():
    lease = SimpleNamespace(ensure=lambda: None, event=lambda *_: None)
    agent = Agent(None, None, lease, {})
    text = {"key": "s", "id": "s", "asset_id": "v", "revision": 1, "text": "助听器"}
    state = {
        "question": "00:14的画面有什么设备",
        "mode": "ASK",
        "seen": {"s": text},
        "citation_offers": {"s": {"key": "s", "quote": "助听器"}},
        "response": {
            "content": json.dumps(
                {"answer": "助听器[1]", "answer_type": "grounded", "citations": [{"id": "s"}]}
            )
        },
    }
    result = agent.verify(state)
    assert not result["result"] and "pixel evidence" in result["error"]
    assert agent.scoped_hits([text], state["question"]) == []
    frame = {"frame_id": "f", "asset_id": "v", "revision": 1, "source": "VISUAL", "start_ms": 20000}
    state.update(
        visual_frames={"f": frame},
        citation_offers={"f": {"frame_id": "f"}},
        response={"content": json.dumps({"answer": "设备[1]", "citations": [{"id": "f"}]})},
    )
    assert not agent.verify(state)["result"]


def test_malformed_visual_citation_is_repairable_instead_of_crashing_the_job():
    lease = SimpleNamespace(ensure=lambda: None, event=lambda *_: None)
    agent = Agent(None, None, lease, {})
    checked = agent.verify(
        {
            "question": "只看00:14的画面",
            "mode": "ASK",
            "response": {
                "content": json.dumps(
                    {
                        "answer": "x[1]",
                        "answer_type": "grounded",
                        "citations": ["bad schema"],
                    }
                )
            },
        }
    )
    assert checked["result"] == {} and "object" in checked["error"]


def reader_fixture(tmp_path, monkeypatch):
    downloads, decodes, posts = [], [], []

    def download(owner, source, path, ensure):
        ensure()
        downloads.append(source["content_hash"])
        path.write_bytes(b"source")

    def run(args, ensure, timeout=30):
        ensure()
        if args[0] == "ffprobe":
            return json.dumps({"format": {"duration": "48"}})
        decodes.append(args)
        Image.new("RGB", (16, 16), color="blue").save(args[-1], format="JPEG")
        return ""

    def post(path, body):
        posts.append(body)
        raw = base64.b64decode(body["jpeg_base64"])
        assert hashlib.sha256(raw).hexdigest() == body["frame_sha"]
        return {
            "frame_id": "f",
            "asset_id": body["asset_id"],
            "revision": body["revision"],
            "video_sha": body["video_sha"],
            "frame_sha": body["frame_sha"],
            "start_ms": body["time_ms"],
        }

    monkeypatch.setattr("videoatlas.visual.run_process", run)
    lease = SimpleNamespace(
        ensure=lambda: None, control=SimpleNamespace(post=post), job={"id": "j"}, credentials=lambda: {}
    )
    payload = {
        "owner": "a",
        "sources": [{"id": "v", "revision": 1, "content_hash": "b" * 64, "kind": "VIDEO"}],
    }
    reader = VisualReader(
        Settings(_env_file=None, data=tmp_path), SimpleNamespace(download=download), lease, payload
    )
    return reader, downloads, decodes, posts


def test_warm_frames_skip_full_video_download_but_still_register_the_current_job(tmp_path, monkeypatch):
    reader, downloads, decodes, posts = reader_fixture(tmp_path, monkeypatch)
    first = reader.read("v", [14000])
    reader.lease.job = {"id": "new-job"}
    assert reader.read("v", [14000]) == first
    assert len(downloads) == len(decodes) == 1 and len(posts) == 2
    assert not list(tmp_path.rglob("source.bin"))
    with pytest.raises(ValueError, match="duration"):
        reader.read("v", [50000])
    assert len(downloads) == 1


@pytest.mark.parametrize("corruption", ["pixels", "metadata", "version"])
def test_corrupt_cached_frame_is_recovered_from_source_before_publishing(tmp_path, monkeypatch, corruption):
    reader, downloads, decodes, posts = reader_fixture(tmp_path, monkeypatch)
    first = reader.read("v", [14000])[0]
    directory = next((tmp_path / "visual").iterdir())
    if corruption == "pixels":
        (directory / "14000.jpg").write_bytes(b"tampered")
    elif corruption == "metadata":
        (directory / "14000.json").write_text("[]")
    else:
        metadata = json.loads((directory / "14000.json").read_text())
        metadata["revision"] = 99
        (directory / "14000.json").write_text(json.dumps(metadata))
    assert reader.read("v", [14000])[0]["frame_sha"] == first["frame_sha"]
    assert len(downloads) == len(decodes) == len(posts) == 2


def test_source_version_and_owner_do_not_share_frame_cache(tmp_path, monkeypatch):
    reader, downloads, decodes, _ = reader_fixture(tmp_path, monkeypatch)
    reader.read("v", [14000])
    reader.payload["sources"][0]["revision"] = 2
    reader.read("v", [14000])
    reader.payload["owner"] = "another"
    reader.read("v", [14000])
    assert len(downloads) == len(decodes) == 3

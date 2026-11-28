"""Export three small audio windows from the existing authorized test video."""

import hashlib
import json
import sqlite3
from pathlib import Path

from videoatlas.config import load
from videoatlas.media import media_input, run_process
from videoatlas.storage import Storage


def main():
    root = Path(__file__).resolve().parents[1]
    settings = load()
    original = json.loads(
        (root / ".local/verification/optimization-r1-live.json").read_text(encoding="utf-8")
    )
    with sqlite3.connect((settings.data / "evidence.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
        owners = db.execute(
            "SELECT DISTINCT owner FROM span WHERE course=? AND asset=?",
            (original["course"], original["asset"]),
        ).fetchall()
    if len(owners) != 1:
        raise ValueError("Expected the previously authorized test video's owner")
    owner = owners[0][0]
    storage = Storage(settings)
    objects = storage.s3.list_objects_v2(
        Bucket=settings.s3_bucket, Prefix=f"{owner}/{original['asset']}/"
    ).get("Contents", [])
    if len(objects) != 1 or objects[0]["Size"] > 500 * 1024**2:
        raise ValueError("Expected one bounded original video object")
    directory = root / ".local/verification/asr-batch-samples"
    directory.mkdir(exist_ok=True)
    source = directory / "source.mp4"
    manifest = {"source_sha256": original["source_sha256"], "windows": []}
    try:
        storage.download(
            owner,
            {
                "id": original["asset"],
                "object_key": objects[0]["Key"],
                "content_hash": original["source_sha256"],
                "byte_size": objects[0]["Size"],
            },
            source,
        )
        for name, start in (("opening", 0), ("middle", 780), ("ending", 1560)):
            audio = directory / (name + ".wav")
            run_process(
                [
                    settings.ffmpeg,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    str(start),
                    *media_input(source),
                    "-t",
                    "45",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    "-y",
                    str(audio),
                ],
                lambda: None,
                120,
            )
            manifest["windows"].append(
                {
                    "name": name,
                    "start_seconds": start,
                    "duration_seconds": 45,
                    "audio_sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
                }
            )
    finally:
        source.unlink(missing_ok=True)
    (directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("Exported three 45-second audio samples; full temporary video removed; original object retained")


if __name__ == "__main__":
    main()

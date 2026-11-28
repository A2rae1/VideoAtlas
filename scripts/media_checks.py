"""Small real FFmpeg/OCR error-path checks; no model API calls."""

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont
from videoatlas.config import load
from videoatlas.media import MediaParser


def main():
    settings = load()
    root = Path(__file__).resolve().parents[1] / ".local/verification/media"
    root.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (1200, 600), "white")
    ImageDraw.Draw(image).text(
        (80, 100),
        "缓存未命中，查询数据库。",
        font=ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 48),
        fill="black",
    )
    image.save(root / "slide.png")
    video = root / "silent.mp4"
    subprocess.run(
        [
            settings.ffmpeg,
            "-loglevel",
            "error",
            "-y",
            "-loop",
            "1",
            "-i",
            str(root / "slide.png"),
            "-t",
            "2",
            "-vf",
            "format=yuv420p",
            "-an",
            str(video),
        ],
        check=True,
        capture_output=True,
    )
    parser = MediaParser(settings)
    lease = SimpleNamespace(ensure=lambda: None, progress=lambda *args: None)
    spans = parser.video(video, root, lease)
    checks = [
        {
            "name": "silent slide uses OCR without invented ASR",
            "passed": bool(spans)
            and all(s["source"] == "OCR" for s in spans)
            and any("缓存" in s["text"] for s in spans),
        }
    ]
    invalid = root / "invalid.bin"
    invalid.write_bytes(b"not video")
    try:
        parser.video(invalid, root, lease)
        checks.append({"name": "invalid media fails explicitly", "passed": False})
    except RuntimeError:
        checks.append({"name": "invalid media fails explicitly", "passed": True})
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    playlist = root / "untrusted-playlist.mp4"
    playlist.write_text(
        f"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nhttp://127.0.0.1:{server.server_port}/private\n#EXT-X-ENDLIST\n",
        encoding="utf-8",
    )
    try:
        try:
            parser.video(playlist, root, lease)
            rejected = False
        except RuntimeError:
            rejected = True
        checks.append(
            {"name": "uploaded playlist cannot trigger outbound HTTP", "passed": rejected and not requests}
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    (root / "result.json").write_text(
        json.dumps({"checks": checks, "spans": spans}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    assert all(c["passed"] for c in checks)
    print("PASS real silent-video OCR and corrupt-media rejection")


if __name__ == "__main__":
    main()

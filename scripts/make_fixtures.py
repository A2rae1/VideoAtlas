import json
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

root = Path(__file__).resolve().parents[1]
out = root / ".local/fixtures"
out.mkdir(parents=True, exist_ok=True)
cases = [
    (
        "cache",
        "缓存与数据库",
        "今天介绍缓存读取流程。应用先查询缓存，缓存命中就直接返回。缓存没有命中时，查询数据库，再把结果放入缓存，并设置过期时间。更新数据时，先更新数据库，再删除缓存。删除失败需要重试。不能把缓存当成唯一的数据来源。",
        [
            "先查缓存，命中返回",
            "未命中：查询数据库并回填缓存",
            "更新数据库，再删除缓存",
            "删除失败重试；设置过期时间",
        ],
    ),
    (
        "transactions",
        "数据库事务",
        "这一节介绍事务。转账需要把扣款和入账放在同一个事务中。如果入账失败，扣款也要回滚。原子性保证这些操作一起成功或者一起失败。隔离级别控制并发事务之间可见的数据。数据库索引可以加快查询，但索引也增加了写入维护的成本。",
        [
            "转账：扣款与入账同一事务",
            "失败回滚，原子性",
            "隔离级别控制并发可见性",
            "索引加速查询，也增加写入成本",
        ],
    ),
]
manifest = []
for name, title, speech, points in cases:
    text = out / (name + ".txt")
    text.write_text(speech, encoding="utf-8")
    wav = out / (name + ".wav")
    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(root / "scripts/speak.ps1"),
            "-TextFile",
            str(text),
            "-OutputFile",
            str(wav),
        ],
        check=True,
        capture_output=True,
    )
    slide = out / (name + ".png")
    image = Image.new("RGB", (1280, 720), "#f4f7ff")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 42)
    draw.text((75, 75), title, font=font, fill="#26438c")
    for i, point in enumerate(points):
        draw.text(
            (85, 220 + i * 90),
            point,
            font=ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 30),
            fill="#33445e",
        )
    image.save(slide)
    video = out / (name + ".mp4")
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-loop",
            "1",
            "-i",
            str(slide),
            "-i",
            str(wav),
            "-c:v",
            "libx264",
            "-tune",
            "stillimage",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(video),
        ],
        check=True,
    )
    manifest.append(
        {
            "name": name,
            "title": title,
            "video": str(video),
            "speech": speech,
            "slide": points,
            "origin": "synthetic; authored text, Windows TTS and generated slide; not a real-world quality benchmark",
        }
    )
(out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
print("Created two synthetic speech + slide video fixtures.")

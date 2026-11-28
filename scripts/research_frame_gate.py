"""Probe why perceptual near-duplicate thresholds need a text-change guard; not an OCR quality benchmark."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def dhash(image):
    pixels = np.asarray(image.convert("L").resize((17, 16), Image.Resampling.LANCZOS))
    return (pixels[:, 1:] > pixels[:, :-1]).flatten()


def main():
    root = Path(__file__).resolve().parents[2]
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--output", type=Path, default=root / "项目八股/审查/2026-11-23/第十七轮/感知去重反例.json"
    )
    cli.add_argument("--work", type=Path, default=root / "VideoAtlas/.local/verification/r17-frame-gate")
    args = cli.parse_args()
    out = args.output
    if out.exists():
        raise ValueError("Preserve evidence")
    work = args.work
    work.mkdir(exist_ok=False)
    (work / "harness.py").write_bytes(Path(__file__).read_bytes())
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    font = ImageFont.truetype(str(font_path), 28)
    frames = []
    for index, word in enumerate(["允许取消", "禁止取消", "允许关闭", "允许取消"]):
        image = Image.new("RGB", (1280, 720), "white")
        draw = ImageDraw.Draw(image)
        draw.text((60, 60), "工单服务：状态转换与事务控制", font=font, fill="black")
        draw.text((60, 180), "规则：" + word, font=font, fill="black")
        draw.text((60, 300), "校验权限 → 检查状态 → 提交事务 → 发送通知", font=font, fill="black")
        image.save(work / f"{index}.png")
        frames.append(image)
    base = np.asarray(frames[0]).astype(np.int16)
    results = []
    for word, image in zip(["允许取消", "禁止取消", "允许关闭", "允许取消"], frames, strict=True):
        diff = np.abs(np.asarray(image).astype(np.int16) - base).mean(axis=2)
        tile_max = max(
            diff[y : y + 32, x : x + 32].mean() for y in range(0, 720, 32) for x in range(0, 1280, 32)
        )
        results.append(
            dict(
                text=word,
                dhash_256_bit_distance=int(np.count_nonzero(dhash(image) != dhash(frames[0]))),
                changed_pixels=int(np.count_nonzero(diff)),
                max_tile_mean_absolute_difference=float(tile_max),
            )
        )
    out.write_text(
        json.dumps(
            dict(
                scope=__doc__,
                generated_fixture=True,
                production_ocr_calls=0,
                font_sha256=hashlib.sha256(font_path.read_bytes()).hexdigest(),
                harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                cases=results,
            ),
            ensure_ascii=False,
            indent=2,
        ),
        "utf-8",
    )
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()

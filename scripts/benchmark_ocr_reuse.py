"""Fixed-pixel OCR baseline/reuse ablation; output agreement is not human ground truth."""

import argparse
import hashlib
import importlib.metadata
import json
import time
from pathlib import Path

from rapidocr import RapidOCR
from research_ocr_reuse import ExactCTCSession


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=["baseline", "reuse"])
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    if args.output.exists():
        raise ValueError("Preserve previous evidence")
    root = Path(__file__).resolve().parents[1]
    begin = time.perf_counter()
    ocr = RapidOCR(
        params={
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )
    ocr._load_det_model()
    ocr._load_cls_model()
    rec = ocr._load_rec_model()
    cache = ExactCTCSession(rec.session)
    if args.mode == "reuse":
        rec.session = cache
    report = dict(
        scope=__doc__,
        mode=args.mode,
        init_seconds=time.perf_counter() - begin,
        version=importlib.metadata.version("rapidocr"),
        images=[],
        provider_calls=0,
    )
    for name in ("30.png", "300.png", "900.png", "1200.png"):
        path = root / ".local/verification/r16-ocr" / name
        start = time.perf_counter()
        output = ocr(str(path))
        report["images"].append(
            dict(
                name=name,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                seconds=time.perf_counter() - start,
                texts=list(output.txts),
                scores=[float(x) for x in output.scores],
                reuse=cache.stats(),
            )
        )
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        print(name, round(report["images"][-1]["seconds"], 3), cache.stats(), flush=True)


if __name__ == "__main__":
    main()

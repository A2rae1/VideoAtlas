"""Profile unchanged OCR and exact normalized-batch reuse; no inference is skipped."""

import hashlib
import importlib.metadata
import json
import time
from pathlib import Path

import numpy as np
from rapidocr import RapidOCR


def main():
    root = Path(__file__).resolve().parents[1]
    out = root.parent / "项目八股/审查/2026-11-23/第十九轮/OCR分阶段与精确批次复用观察.json"
    if out.exists():
        raise ValueError("Preserve previous evidence")
    out.parent.mkdir(parents=True, exist_ok=True)
    config = {
        "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    }
    begin = time.perf_counter()
    engine = RapidOCR(params=config)
    engine._load_det_model()
    engine._load_cls_model()
    recognizer = engine._load_rec_model()
    report = dict(
        scope=__doc__,
        rapidocr=importlib.metadata.version("rapidocr"),
        config=config,
        initialization_seconds=time.perf_counter() - begin,
        images=[],
        provider_calls=0,
    )
    seen, current = set(), {}
    session = recognizer.session

    class ObserveSession:
        def __getattr__(self, name):
            return getattr(session, name)

        def __call__(self, tensor):
            start = time.perf_counter()
            key = hashlib.sha256(
                str((tensor.dtype.str, tensor.shape)).encode() + tensor.tobytes()
            ).hexdigest()
            current["hash_seconds"] += time.perf_counter() - start
            repeated = key in seen
            seen.add(key)
            current["batches"].append(
                dict(shape=list(tensor.shape), sha256=key, previous_exact_batch=repeated)
            )
            start = time.perf_counter()
            result = session(tensor)
            current["recognizer_inference_seconds"] += time.perf_counter() - start
            return result

    recognizer.session = ObserveSession()
    for name in ("detect_and_crop", "cls_and_rotate", "recognize_txt"):
        original = getattr(engine, name)

        def measured(*args, _name=name, _original=original, **kwargs):
            start = time.perf_counter()
            result = _original(*args, **kwargs)
            current[_name + "_seconds"] += time.perf_counter() - start
            return result

        setattr(engine, name, measured)
    for name in ("30.png", "300.png", "900.png", "1200.png"):
        path = root / ".local/verification/r16-ocr" / name
        current = dict(
            input=name,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            batches=[],
            hash_seconds=0.0,
            recognizer_inference_seconds=0.0,
            detect_and_crop_seconds=0.0,
            cls_and_rotate_seconds=0.0,
            recognize_txt_seconds=0.0,
        )
        start = time.perf_counter()
        result = engine(str(path))
        current.update(
            total_seconds=time.perf_counter() - start,
            texts=list(result.txts) if result.txts is not None else [],
            scores=np.asarray(result.scores).tolist(),
        )
        report["images"].append(current)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        print(
            name,
            round(current["total_seconds"], 3),
            [(k, round(current[k], 3)) for k in current if k.endswith("_seconds")],
            "exact repeated batches",
            sum(b["previous_exact_batch"] for b in current["batches"]),
            flush=True,
        )


if __name__ == "__main__":
    main()

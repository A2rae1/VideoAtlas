"""Private, sequential OCR subprocess protocol. No HTTP server or model API."""

import argparse
import hashlib
import importlib.metadata
import json
import sys
import time
from pathlib import Path


def main():
    initialized_at = time.perf_counter()
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--device", type=int, required=True)
    args = cli.parse_args()
    import onnxruntime as ort
    from PIL import Image
    from rapidocr import RapidOCR

    if ort.__version__ != "1.24.4":
        raise RuntimeError("OCR_DML_VERSION_MISMATCH")
    if importlib.metadata.version("rapidocr") != "3.10.0":
        raise RuntimeError("OCR_DML_VERSION_MISMATCH")
    if "DmlExecutionProvider" not in ort.get_available_providers():
        raise RuntimeError("OCR_DML_PROVIDER_MISSING")
    import rapidocr

    models = Path(rapidocr.__file__).parent / "models"
    for name in (
        "PP-OCRv6_det_small.onnx",
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "PP-OCRv6_rec_small.onnx",
    ):
        if not (models / name).is_file():
            raise RuntimeError("OCR_LOCAL_MODEL_MISSING")
    engine = RapidOCR(
        params={
            "Global.log_level": "critical",
            # Explicit local paths bypass RapidOCR's implicit auto-download.
            "Det.model_path": str(models / "PP-OCRv6_det_small.onnx"),
            "Cls.model_path": str(models / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
            "Rec.model_path": str(models / "PP-OCRv6_rec_small.onnx"),
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )
    engine._load_det_model()
    engine._load_cls_model()
    rec = engine._load_rec_model()
    model = models / "PP-OCRv6_rec_small.onnx"
    options = ort.SessionOptions()
    options.log_severity_level = 3
    options.enable_mem_pattern = False
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.intra_op_num_threads, options.inter_op_num_threads = 2, 1
    session = ort.InferenceSession(
        str(model), sess_options=options, providers=[("DmlExecutionProvider", {"device_id": args.device})]
    )
    if session.get_providers()[0] != "DmlExecutionProvider":
        raise RuntimeError("OCR_DML_NOT_ACTIVE")
    if session.get_modelmeta().custom_metadata_map != rec.session.session.get_modelmeta().custom_metadata_map:
        raise RuntimeError("OCR_MODEL_METADATA_MISMATCH")
    rec.session.session = session
    print(
        json.dumps(
            dict(
                ready=True,
                provider=session.get_providers()[0],
                onnxruntime=ort.__version__,
                model_sha256=hashlib.sha256(model.read_bytes()).hexdigest(),
                initialization_seconds=time.perf_counter() - initialized_at,
            )
        ),
        flush=True,
    )
    while raw := sys.stdin.buffer.readline(32769):
        if len(raw) > 32768 or not raw.endswith(b"\n"):
            raise RuntimeError("OCR_REQUEST_LIMIT")
        request = json.loads(raw)
        path = Path(request["path"])
        if path.suffix.lower() != ".png" or not 0 < path.stat().st_size <= 16 * 1024**2:
            raise ValueError("OCR_INPUT_LIMIT")
        with Image.open(path) as image:
            if image.width * image.height > 25_000_000:
                raise ValueError("OCR_INPUT_LIMIT")
        started = time.perf_counter()
        output = engine(str(path))
        elapsed = time.perf_counter() - started
        rows = output.txts if output.txts is not None else []
        scores = output.scores if output.scores is not None else []
        text = "\n".join(t for t, s in zip(rows, scores, strict=True) if s >= 0.55)
        if len(text.encode("utf-8")) > 256 * 1024:
            raise ValueError("OCR_RESULT_LIMIT")
        stages = output.elapse_list
        print(
            json.dumps(
                {"id": request["id"], "text": text, "engine_seconds": elapsed, "stage_seconds": stages},
                ensure_ascii=False,
                allow_nan=False,
            ),
            flush=True,
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001 - sanitized private subprocess boundary
        code = str(error)
        allowed = {
            "OCR_DML_VERSION_MISMATCH",
            "OCR_DML_PROVIDER_MISSING",
            "OCR_LOCAL_MODEL_MISSING",
            "OCR_DML_NOT_ACTIVE",
            "OCR_MODEL_METADATA_MISMATCH",
            "OCR_REQUEST_LIMIT",
            "OCR_INPUT_LIMIT",
            "OCR_RESULT_LIMIT",
        }
        print(json.dumps({"error": code if code in allowed else "OCR_DML_EXECUTION_FAILED"}), flush=True)
        raise SystemExit(1) from None

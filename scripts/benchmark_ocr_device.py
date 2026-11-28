"""Isolated OCR provider ablation with unchanged model, batch and frame pixels."""

import argparse
import collections
import hashlib
import json
import time
from pathlib import Path

import onnxruntime as ort
from rapidocr import RapidOCR


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=["cpu", "dml"])
    cli.add_argument("output", type=Path)
    cli.add_argument("--device", type=int, default=0)
    args = cli.parse_args()
    if args.output.exists():
        raise ValueError("Preserve evidence")
    root = Path(__file__).resolve().parents[1]
    work = args.output.with_suffix(".work")
    work.mkdir(exist_ok=False)
    (work / "harness.py").write_bytes(Path(__file__).read_bytes())
    start = time.perf_counter()
    engine = RapidOCR(
        params={
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )
    engine._load_det_model()
    engine._load_cls_model()
    rec = engine._load_rec_model()
    old_session = rec.session.session
    options = ort.SessionOptions()
    options.enable_mem_pattern = False
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.intra_op_num_threads, options.inter_op_num_threads = 2, 1
    options.enable_profiling = True
    options.profile_file_prefix = str(work / "provider")
    model = root / "worker/.venv/Lib/site-packages/rapidocr/models/PP-OCRv6_rec_small.onnx"
    provider = "DmlExecutionProvider" if args.mode == "dml" else "CPUExecutionProvider"
    session = ort.InferenceSession(
        str(model),
        sess_options=options,
        providers=[(provider, {"device_id": args.device})] if args.mode == "dml" else [provider],
    )
    assert session.get_providers()[0] == provider
    assert session.get_modelmeta().custom_metadata_map == old_session.get_modelmeta().custom_metadata_map
    rec.session.session = session
    report = dict(
        scope=__doc__,
        mode=args.mode,
        device=args.device,
        onnxruntime=ort.__version__,
        providers=session.get_providers(),
        model_sha256=hashlib.sha256(model.read_bytes()).hexdigest(),
        init_seconds=time.perf_counter() - start,
        images=[],
        provider_calls=0,
    )
    if args.mode == "dml":
        from windows_gpu_adapters import adapters

        report["adapters"] = adapters()
    for name in ("30.png", "300.png", "900.png", "1200.png"):
        path = root / ".local/verification/r16-ocr" / name
        begin = time.perf_counter()
        result = engine(str(path))
        report["images"].append(
            dict(
                name=name,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                seconds=time.perf_counter() - begin,
                texts=list(result.txts),
                scores=[float(s) for s in result.scores],
            )
        )
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        print(name, round(report["images"][-1]["seconds"], 3), flush=True)
    trace = json.loads(Path(session.end_profiling()).read_text("utf-8"))
    report["executed_node_providers"] = dict(
        collections.Counter(
            e.get("args", {}).get("provider")
            for e in trace
            if e.get("cat") == "Node" and e.get("args", {}).get("provider")
        )
    )
    if args.mode == "dml":
        assert report["executed_node_providers"].get(provider, 0) > 0
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")


if __name__ == "__main__":
    main()

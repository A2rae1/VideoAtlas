import json
import os
from pathlib import Path

from dotenv import load_dotenv


def main():
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    cache = root / ".local/worker/models"
    cache.mkdir(parents=True, exist_ok=True)
    from fastembed import TextEmbedding
    from faster_whisper import WhisperModel
    from rapidocr import RapidOCR

    WhisperModel(
        os.getenv("ASR_MODEL", "small"),
        device="cpu",
        compute_type="int8",
        cpu_threads=2,
        download_root=str(cache / "asr"),
    )
    model = TextEmbedding(
        model_name=os.getenv(
            "EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        ),
        cache_dir=str(cache / "embedding"),
        threads=2,
    )
    vector = next(model.embed(["视频知识检索"]))
    ocr = RapidOCR(params={"EngineConfig.onnxruntime.intra_op_num_threads": 2})
    # RapidOCR initializes lazily: constructing it alone does not fetch models.
    ocr._load_det_model()
    ocr._load_cls_model()
    ocr._load_rec_model()
    (root / ".local/models-ready.json").write_text(
        json.dumps(
            {
                "asr": True,
                "embedding_dimension": len(vector),
                "ocr_imported": True,
                "ocr_models_prepared": True,
            }
        ),
        encoding="utf-8",
    )
    print("CPU speech, embedding and OCR dependencies prepared.")


if __name__ == "__main__":
    main()

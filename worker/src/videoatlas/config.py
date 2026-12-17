from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT / ".env", extra="ignore", populate_by_name=True)
    control_url: str = Field("http://127.0.0.1:8096", alias="ATLAS_CONTROL_URL")
    worker_url: str = Field("http://127.0.0.1:8097", alias="ATLAS_WORKER")
    internal_token: SecretStr = Field(SecretStr(""), alias="ATLAS_INTERNAL_TOKEN")
    metrics_token: SecretStr = Field(SecretStr(""), alias="ATLAS_METRICS_TOKEN")
    data: Path = Field(PROJECT / ".local/worker", alias="ATLAS_WORKER_DATA")
    s3_endpoint: str = Field("http://127.0.0.1:19020", alias="ATLAS_S3_ENDPOINT")
    s3_access: str = Field("videoatlas", alias="ATLAS_S3_ACCESS")
    s3_secret: SecretStr = Field(SecretStr(""), alias="ATLAS_S3_SECRET")
    s3_bucket: str = Field("videoatlas", alias="ATLAS_S3_BUCKET")
    storage: str = Field("s3", alias="ATLAS_STORAGE")
    local_object_root: Path = Field(PROJECT / ".local/control/objects", alias="ATLAS_LOCAL_OBJECT_ROOT")
    live_model_enabled: bool = False
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_model: str = "deepseek-flash"
    deepseek_thinking: bool = True
    deepseek_reasoning_effort: Literal["low", "high"] = "high"
    asr_model: str = "small"
    asr_device: Literal["cpu", "cuda"] = "cpu"
    asr_cuda_libraries: Path | None = None
    asr_gpu_min_free_mib: int = Field(1024, ge=512, le=8192)
    media_parallel: bool = True
    ocr_streaming: bool = False
    ocr_device: Literal["cpu", "dml"] = "cpu"
    ocr_dml_runtime: Path | None = None
    ocr_dml_device: int = Field(0, ge=0, le=15)
    asr_cpu_threads: int = Field(2, ge=1, le=4)
    asr_beam_size: int = Field(3, ge=1, le=5)
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_revision: str = "1"
    embedding_cache_limit: int = Field(20000, ge=100, le=100000)
    qdrant_url: str = "http://127.0.0.1:16335"
    elasticsearch_url: str = ""
    model_workers: int = Field(1, ge=1, le=2)
    skill_context_policy: Literal["routed", "all"] = "routed"
    answer_review_enabled: bool = False
    semantic_review_enabled: bool = False
    comparison_evidence: bool = True
    evidence_groups: bool = True
    max_duration_seconds: int = 7200
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"

    @property
    def llm_profile(self):
        return f"thinking-{self.deepseek_reasoning_effort}-8k" if self.deepseek_thinking else "standard"

    @property
    def embedding_identity(self):
        return self.embedding_model + "@" + self.embedding_revision


def load() -> Settings:
    settings = Settings()
    settings.data.mkdir(parents=True, exist_ok=True)
    return settings

import hashlib
import os
from pathlib import Path

import boto3
from botocore.config import Config

from .config import Settings


class Storage:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.s3 = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint,
            aws_access_key_id=settings.s3_access,
            aws_secret_access_key=settings.s3_secret.get_secret_value(),
            region_name="us-east-1",
            config=Config(
                signature_version="s3v4",
                retries={"max_attempts": 0},
                s3={"addressing_style": "path"},
                connect_timeout=5,
                read_timeout=10,
            ),
        )

    def download(self, owner: str, asset: dict, target: Path, ensure=lambda: None):
        ensure()
        key = asset["object_key"]
        if not key.startswith(f"{owner}/{asset['id']}/") or ".." in key:
            raise ValueError("Object is not in the job scope")
        if target.exists() and self.digest(target) == asset["content_hash"]:
            return
        temporary = target.with_suffix(".download")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.settings.storage == "local":
                source = (self.settings.local_object_root / key).resolve()
                if not source.is_relative_to(self.settings.local_object_root.resolve()):
                    raise ValueError("Invalid object path")
                with source.open("rb") as src, temporary.open("wb") as dst:
                    while chunk := src.read(1024 * 1024):
                        ensure()
                        dst.write(chunk)
            else:
                response = self.s3.get_object(Bucket=self.settings.s3_bucket, Key=key)
                with response["Body"] as source, temporary.open("wb") as output:
                    while chunk := source.read(1024 * 1024):
                        ensure()
                        output.write(chunk)
            if (
                temporary.stat().st_size != asset["byte_size"]
                or self.digest(temporary) != asset["content_hash"]
            ):
                raise ValueError("Source checksum mismatch")
            ensure()
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def digest(path: Path) -> str:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

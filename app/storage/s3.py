import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import boto3

from app.config import Settings


class S3Storage:
    """Store generated PDF objects in an existing private bucket."""

    def __init__(self, client: Any, bucket: str) -> None:
        if not isinstance(bucket, str) or not bucket.strip():
            raise ValueError("A nonblank bucket is required.")
        self._client = client
        self._bucket = bucket

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _validate_key(key: str) -> None:
        if not isinstance(key, str) or re.fullmatch(r"[0-9a-f]{32}\.pdf", key) is None:
            raise ValueError("Invalid object key.")

    def put(self, key: str, data: bytes) -> None:
        self._validate_key(key)
        self._client.put_object(
            Bucket=self._bucket, Key=key, Body=data, ContentType="application/pdf", IfNoneMatch="*"
        )

    def delete(self, key: str) -> None:
        self._validate_key(key)
        self._client.delete_object(Bucket=self._bucket, Key=key)

    @contextmanager
    def materialize(self, key: str) -> Iterator[Path]:
        self._validate_key(key)
        with TemporaryDirectory(prefix="prod-rag-") as directory:
            path = Path(directory) / "document.pdf"
            with path.open("wb") as file:
                self._client.download_fileobj(self._bucket, key, file)
            yield path


def create_s3_storage(settings: Settings) -> S3Storage | None:
    """Create optional S3 storage using explicit or standard AWS credentials."""
    if settings.s3_bucket is None or settings.s3_bucket == "":
        return None
    if not settings.s3_bucket.strip():
        raise ValueError("A nonblank bucket is required.")
    access = settings.s3_access_key.get_secret_value() if settings.s3_access_key else None
    secret = settings.s3_secret_key.get_secret_value() if settings.s3_secret_key else None
    if bool(access) != bool(secret):
        raise ValueError("S3 access and secret keys must both be provided.")
    client = boto3.client(
        "s3",
        endpoint_url=str(settings.s3_endpoint_url) if settings.s3_endpoint_url else None,
        region_name=settings.s3_region,
        aws_access_key_id=access,
        aws_secret_access_key=secret,
    )
    return S3Storage(client, settings.s3_bucket)

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any


class S3Storage:
    """Store generated PDF objects in an existing private bucket."""

    def __init__(self, client: Any, bucket: str) -> None:
        if not isinstance(bucket, str) or not bucket.strip():
            raise ValueError("A nonblank bucket is required.")
        self._client = client
        self._bucket = bucket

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

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

import boto3

from app.config import Settings


async def _finish_after_cancellation(task: asyncio.Task) -> bool:
    """Wait for in-flight work despite repeated cancellation requests."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:  # noqa: BLE001 - The caller is already cancelling.
            break
    return not task.cancelled() and task.exception() is None


class S3Storage:
    """Store generated document objects in an existing private bucket."""

    def __init__(self, client: Any, bucket: str) -> None:
        self._validate_bucket(bucket)
        self._client = client
        self._bucket = bucket

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _validate_bucket(bucket: str) -> None:
        if not isinstance(bucket, str) or re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) is None:
            raise ValueError("Invalid bucket name.")

    @staticmethod
    def _validate_key(key: str) -> None:
        if not isinstance(key, str) or re.fullmatch(r"[0-9a-f]{32}\.(?:pdf|txt|html|docx)", key) is None:
            raise ValueError("Invalid object key.")

    def reference(self, key: str) -> str:
        self._validate_key(key)
        return f"s3://{self._bucket}/{key}"

    def key_from_reference(self, reference: str) -> str:
        if not isinstance(reference, str):
            raise TypeError("Storage reference must be a string.")
        parsed = urlsplit(reference)
        if parsed.scheme != "s3" or parsed.netloc != self._bucket or parsed.query or parsed.fragment:
            raise ValueError("Invalid storage reference.")
        key = parsed.path.removeprefix("/")
        self._validate_key(key)
        return key

    async def process_materialized(self, key: str, process: Callable[[Path], Awaitable[Any]]) -> Any:
        """Keep the temporary copy until a cancelled download or processor has stopped."""
        manager = self.materialize(key)
        entered = False
        download = asyncio.create_task(asyncio.to_thread(manager.__enter__))
        try:
            try:
                path = await asyncio.shield(download)
                entered = True
            except asyncio.CancelledError:
                entered = await _finish_after_cancellation(download)
                raise
            task = asyncio.ensure_future(process(path))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await _finish_after_cancellation(task)
                raise
        finally:
            if entered:
                cleanup = asyncio.create_task(asyncio.to_thread(manager.__exit__, None, None, None))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await _finish_after_cancellation(cleanup)
                    raise

    def put(self, key: str, data: bytes) -> None:
        self._validate_key(key)
        self._client.put_object(
            Bucket=self._bucket, Key=key, Body=data,
            ContentType={".pdf": "application/pdf", ".txt": "text/plain", ".html": "text/html",
                         ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}[Path(key).suffix],
            IfNoneMatch="*"
        )

    def delete(self, key: str) -> None:
        self._validate_key(key)
        self._client.delete_object(Bucket=self._bucket, Key=key)

    def list_before(self, cutoff: datetime) -> list[str]:
        keys = []
        pages = self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket)
        for page in pages:
            for item in page.get("Contents", []):
                key = item["Key"]
                if re.fullmatch(r"[0-9a-f]{32}\.(?:pdf|txt|html|docx)", key) and item["LastModified"] < cutoff:
                    keys.append(key)
        return sorted(keys)

    @contextmanager
    def materialize(self, key: str) -> Iterator[Path]:
        self._validate_key(key)
        with TemporaryDirectory(prefix="prod-rag-") as directory:
            path = Path(directory) / f"document{Path(key).suffix}"
            with path.open("wb") as file:
                self._client.download_fileobj(self._bucket, key, file)
            yield path


def create_s3_storage(settings: Settings) -> S3Storage | None:
    """Create optional S3 storage using explicit or standard AWS credentials."""
    if settings.s3_bucket is None or settings.s3_bucket == "":
        return None
    S3Storage._validate_bucket(settings.s3_bucket)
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

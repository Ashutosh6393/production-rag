import asyncio
import os
from datetime import timedelta
from unittest.mock import Mock
from uuid import UUID, uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.app as api_app
from app.config import Settings
from app.db.models import DocumentVersion, DocumentVersionStatus, IngestionJob, OutboxEvent


def test_background_upload_saves_job_and_message_together(monkeypatch, tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")
    settings = Settings(_env_file=None, database_url=url, local_api_key=SecretStr("test-local-api-key"),
                        local_upload_directory=tmp_path, background_processing_enabled=True)
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)
    qdrant = Mock()
    monkeypatch.setattr(api_app, "QdrantClientManager", Mock(return_value=qdrant))
    processor = Mock()
    monkeypatch.setattr(api_app, "DocumentProcessingService", Mock(return_value=processor))
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), "Sample document")
    body = pdf.tobytes()
    pdf.close()

    with TestClient(api_app.app) as client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key",
        })
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        status = client.get(f"/jobs/{job_id}", headers={"X-API-Key": "test-local-api-key"})
        assert status.status_code == 200 and status.json()["status"] == "PENDING"
        assert status.json()["attempt_count"] == 0 and status.json()["max_attempts"] == 3
        assert status.json()["error_code"] is None and status.json()["retry_at"] is None

        async def set_retry():
            engine = create_async_engine(url)
            try:
                async with engine.begin() as connection:
                    await connection.execute(update(IngestionJob).where(IngestionJob.id == UUID(job_id)).values(
                        attempt_count=1, last_error_code="DOWNLOAD_FAILED",
                        last_error_message="private details", available_at=func.clock_timestamp() + timedelta(seconds=30),
                    ))
            finally:
                await engine.dispose()

        asyncio.run(set_retry())
        retry = client.get(f"/jobs/{job_id}", headers={"X-API-Key": "test-local-api-key"})
        assert retry.status_code == 200 and retry.json()["error_code"] == "DOWNLOAD_FAILED"
        assert retry.json()["attempt_count"] == 1 and retry.json()["retry_at"] is not None
        assert "private details" not in retry.text
        settings.local_principal_id = uuid4()
        denied = client.get(f"/jobs/{job_id}", headers={"X-API-Key": "test-local-api-key"})
        assert denied.status_code == 404
    assert response.status_code == 202
    data = response.json()
    assert data["status"] == "QUEUED"
    processor.process_version.assert_not_called()
    assert len(list(tmp_path.glob("*.pdf"))) == 1

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                version = await session.get(DocumentVersion, UUID(data["version_id"]))
                job = await session.get(IngestionJob, UUID(data["job_id"]))
                message = await session.scalar(select(OutboxEvent).where(OutboxEvent.tenant_id == version.tenant_id))
                assert version.status is DocumentVersionStatus.QUEUED
                assert job.document_version_id == version.id
                assert message.payload == {"job_id": data["job_id"]}
                await session.delete(message)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_s3_background_upload_saves_private_source(monkeypatch, tmp_path, caplog):
    import boto3

    url = os.environ.get("TEST_DATABASE_URL")
    endpoint = os.environ.get("TEST_S3_ENDPOINT")
    bucket = os.environ.get("TEST_S3_BUCKET")
    access = os.environ.get("TEST_S3_ACCESS_KEY")
    secret = os.environ.get("TEST_S3_SECRET_KEY")
    if not all((url, endpoint, bucket, access, secret)):
        pytest.skip("Set disposable PostgreSQL and S3 test settings.")
    settings = Settings(_env_file=None, database_url=url, local_api_key=SecretStr("test-local-api-key"),
                        local_upload_directory=tmp_path, background_processing_enabled=True,
                        s3_bucket=bucket, s3_endpoint_url=endpoint,
                        s3_access_key=SecretStr(access), s3_secret_key=SecretStr(secret))
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)
    monkeypatch.setattr(api_app, "QdrantClientManager", Mock())
    monkeypatch.setattr(api_app, "DocumentProcessingService", Mock())
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), "Sample document")
    body = pdf.tobytes()
    pdf.close()
    with TestClient(api_app.app) as client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 202, caplog.text
    data = response.json()
    assert list(tmp_path.iterdir()) == []

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                version = await session.get(DocumentVersion, UUID(data["version_id"]))
                reference = version.source_object_key
                assert reference.startswith(f"s3://{bucket}/")
                message = await session.scalar(select(OutboxEvent).where(OutboxEvent.tenant_id == version.tenant_id))
                await session.delete(message)
                return reference.rsplit("/", 1)[1]
        finally:
            await engine.dispose()

    key = asyncio.run(check())
    s3 = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=access, aws_secret_access_key=secret,
                      region_name="us-east-1")
    try:
        assert s3.get_object(Bucket=bucket, Key=key)["Body"].read() == body
    finally:
        s3.delete_object(Bucket=bucket, Key=key)
        s3.close()

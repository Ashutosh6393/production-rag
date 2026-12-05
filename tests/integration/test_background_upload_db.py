import asyncio
import os
from unittest.mock import Mock
from uuid import UUID, uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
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

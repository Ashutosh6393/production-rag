import asyncio
import os
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.jobs import claim_job, enqueue_document, retry_unstarted_job
from app.db.models import (
    Document,
    DocumentVersion,
    DocumentVersionStatus,
    IngestionJob,
    IngestionJobStatus,
    OutboxEvent,
    Tenant,
)
from app.workers.outbox import dispatch_one
from app.workers.processing import process_job


def test_unstarted_retry_is_claimed_bounded_and_atomic(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tenant_ids = []
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Retry test", slug=f"retry-{uuid4().hex}")
                session.add(tenant)
                await session.flush()
                tenant_ids.append(tenant.id)
                document = Document(tenant_id=tenant.id, title="Retry test")
                session.add(document)
                await session.flush()
                version = DocumentVersion(tenant_id=tenant.id, document_id=document.id, version_number=1,
                    status=DocumentVersionStatus.QUEUED, source_object_key="a" * 32 + ".pdf",
                    original_filename="test.pdf", media_type="application/pdf", content_sha256="a" * 64, size_bytes=1)
                session.add(version)
                await session.flush()
                job = await enqueue_document(session, tenant_id=tenant.id, document_id=document.id, version_id=version.id)
                job_id, version_id, tenant_id = job.id, version.id, tenant.id
            async with factory.begin() as session:
                assert await claim_job(session, job_id=job_id, owner="owner", lease=timedelta(minutes=2))
            async with factory.begin() as session:
                assert await retry_unstarted_job(session, job_id=job_id, owner="wrong") is None
                await session.execute(update(DocumentVersion).where(DocumentVersion.id == version_id).values(status=DocumentVersionStatus.PROCESSING))
                assert await retry_unstarted_job(session, job_id=job_id, owner="owner") is None
                await session.execute(update(DocumentVersion).where(DocumentVersion.id == version_id).values(status=DocumentVersionStatus.QUEUED))
            async with factory.begin() as session:
                await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)))
                assert await retry_unstarted_job(session, job_id=job_id, owner="owner") is None
                await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(lease_expires_at=func.clock_timestamp() + timedelta(minutes=2)))
            async with factory() as session, session.begin():
                assert await retry_unstarted_job(session, job_id=job_id, owner="owner")
                await session.rollback()
            async with factory.begin() as session:
                job = await session.get(IngestionJob, job_id)
                assert job.status is IngestionJobStatus.RUNNING
                assert await session.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.tenant_id == tenant_id)) == 1
                assert await retry_unstarted_job(session, job_id=job_id, owner="owner")
            async with factory.begin() as session:
                job = await session.get(IngestionJob, job_id)
                assert job.status is IngestionJobStatus.PENDING
                assert await session.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.tenant_id == tenant_id)) == 2
                now = await session.scalar(select(func.clock_timestamp()))
                assert timedelta(seconds=20) < job.available_at - now <= timedelta(seconds=30)
                assert await claim_job(session, job_id=job_id, owner="early", lease=timedelta(minutes=2)) is None
                assert not await dispatch_one(session, Mock())
                other = Tenant(name="Other tenant", slug=f"other-{uuid4().hex}")
                session.add(other)
                await session.flush()
                tenant_ids.append(other.id)
                session.add(OutboxEvent(tenant_id=other.id, event_type="document.ingestion.requested",
                                        payload={"job_id": str(job_id)}))
                await session.flush()
                send = Mock()
                assert await dispatch_one(session, send)
                assert send.call_args.kwargs["args"][0] == str(other.id)
                await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(
                    available_at=func.clock_timestamp() - timedelta(seconds=1)))
                assert await dispatch_one(session, Mock())
                assert await claim_job(session, job_id=job_id, owner="owner2", lease=timedelta(minutes=2))
                await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(max_attempts=2))
                assert await retry_unstarted_job(session, job_id=job_id, owner="owner2") is None

            async with factory.begin() as session:
                document = Document(tenant_id=tenant_id, title="Download retry")
                session.add(document)
                await session.flush()
                version = DocumentVersion(tenant_id=tenant_id, document_id=document.id, version_number=1,
                    status=DocumentVersionStatus.QUEUED, source_object_key="s3://test-bucket/" + "b" * 32 + ".pdf",
                    original_filename="test.pdf", media_type="application/pdf", content_sha256="b" * 64, size_bytes=1)
                session.add(version)
                await session.flush()
                job = await enqueue_document(session, tenant_id=tenant_id, document_id=document.id, version_id=version.id)
                retry_job_id, retry_version_id = job.id, version.id
            storage = Mock()
            storage.key_from_reference.return_value = "b" * 32 + ".pdf"
            storage.process_materialized = AsyncMock(side_effect=RuntimeError("download failed"))
            processor = Mock(process_version=AsyncMock())
            for attempt in range(1, 4):
                with pytest.raises(RuntimeError, match="download failed"):
                    await process_job(SimpleNamespace(session_factory=factory), processor, tmp_path,
                                      tenant_id=tenant_id, job_id=retry_job_id, s3_storage=storage)
                async with factory.begin() as session:
                    job = await session.get(IngestionJob, retry_job_id)
                    version = await session.get(DocumentVersion, retry_version_id)
                    assert job.attempt_count == attempt
                    assert job.status is (IngestionJobStatus.PENDING if attempt < 3 else IngestionJobStatus.FAILED)
                    assert version.status is (DocumentVersionStatus.QUEUED if attempt < 3 else DocumentVersionStatus.FAILED)
                    if attempt < 3:
                        now = await session.scalar(select(func.clock_timestamp()))
                        assert timedelta(seconds=30 * attempt - 10) < job.available_at - now <= timedelta(seconds=30 * attempt)
                        await session.execute(update(IngestionJob).where(IngestionJob.id == retry_job_id).values(
                            available_at=func.clock_timestamp() - timedelta(seconds=1)))
            processor.process_version.assert_not_awaited()
        finally:
            async with factory.begin() as session:
                for model in (OutboxEvent, IngestionJob, DocumentVersion, Document):
                    await session.execute(delete(model).where(model.tenant_id.in_(tenant_ids)))
                await session.execute(delete(Tenant).where(Tenant.id.in_(tenant_ids)))
            await engine.dispose()

    asyncio.run(check())

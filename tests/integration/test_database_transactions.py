import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.jobs import enqueue_document
from app.db.lifecycle import DocumentLifecycleNotFoundError, DocumentLifecycleService
from app.db.models import (
    Chunk,
    Document,
    DocumentVersion,
    DocumentVersionStatus,
    IngestionJob,
    OutboxEvent,
    SearchWriteAttempt,
    Tenant,
)


@pytest.fixture
def database_url(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")
    created_tenants = []
    original = create_document

    async def tracked_document(factory):
        tenant_id, document_id = await original(factory)
        created_tenants.append(tenant_id)
        return tenant_id, document_id

    monkeypatch.setitem(globals(), "create_document", tracked_document)
    yield url

    async def cleanup():
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                # Other tests inspect all jobs and messages in this database.
                await connection.execute(update(Document).where(Document.tenant_id.in_(created_tenants))
                                         .values(published_version_id=None))
                for model in (OutboxEvent, SearchWriteAttempt, IngestionJob, Chunk, DocumentVersion, Document):
                    await connection.execute(delete(model).where(model.tenant_id.in_(created_tenants)))
                await connection.execute(delete(Tenant).where(Tenant.id.in_(created_tenants)))
        finally:
            await engine.dispose()

    if created_tenants:
        asyncio.run(cleanup())


async def create_document(factory):
    async with factory.begin() as session:
        tenant = Tenant(name="Integration test", slug=f"test-{uuid4().hex}")
        session.add(tenant)
        await session.flush()
        document = Document(tenant_id=tenant.id, title="Integration test")
        session.add(document)
        await session.flush()
        return tenant.id, document.id


def test_concurrent_allocation_uses_distinct_version_numbers(database_url):
    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            tenant_id, document_id = await create_document(factory)

            async def allocate():
                async with factory.begin() as session:
                    version = await DocumentLifecycleService().allocate_version(
                        session, tenant_id=tenant_id, document_id=document_id
                    )
                    await asyncio.sleep(0.1)
                    return version.version_number

            assert sorted(await asyncio.gather(allocate(), allocate())) == [1, 2]
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_allocation_rejects_a_different_tenant(database_url):
    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            _, document_id = await create_document(factory)
            other_tenant, _ = await create_document(factory)
            async with factory.begin() as session:
                with pytest.raises(DocumentLifecycleNotFoundError):
                    await DocumentLifecycleService().allocate_version(
                        session, tenant_id=other_tenant, document_id=document_id
                    )
                assert await session.scalar(select(func.count()).select_from(DocumentVersion).where(DocumentVersion.document_id == document_id)) == 0
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_rolling_back_job_also_removes_its_message(database_url):
    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            tenant_id, document_id = await create_document(factory)
            async with factory.begin() as session:
                version = await DocumentLifecycleService().allocate_version(
                    session, tenant_id=tenant_id, document_id=document_id
                )
                version.original_filename = "example.pdf"
                version.media_type = "application/pdf"
                version.source_object_key = f"{uuid4().hex}.pdf"
                version.content_sha256 = "a" * 64
                version.size_bytes = 1
                version.status = DocumentVersionStatus.QUEUED
                version_id = version.id

            async with factory() as session, session.begin():
                await enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version_id)
                await session.rollback()

            async with factory() as session:
                assert await session.scalar(select(func.count()).select_from(IngestionJob).where(
                    IngestionJob.tenant_id == tenant_id
                )) == 0
                assert await session.scalar(select(func.count()).select_from(OutboxEvent).where(
                    OutboxEvent.tenant_id == tenant_id
                )) == 0
        finally:
            await engine.dispose()

    asyncio.run(check())



def test_claim_expiry_starts_when_job_is_claimed(database_url):
    from datetime import timedelta

    from app.db.jobs import claim_job

    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            tenant_id, document_id = await create_document(factory)
            async with factory.begin() as session:
                version = await DocumentLifecycleService().allocate_version(
                    session, tenant_id=tenant_id, document_id=document_id
                )
                version.original_filename = "example.pdf"
                version.media_type = "application/pdf"
                version.source_object_key = f"{uuid4().hex}.pdf"
                version.content_sha256 = "a" * 64
                version.size_bytes = 1
                version.status = DocumentVersionStatus.QUEUED
                await session.flush()
                job = await enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version.id)
                job_id = job.id

            async with factory.begin() as session:
                await session.execute(select(func.now()))
                await session.execute(select(func.pg_sleep(2)))
                job = await claim_job(session, job_id=job_id, owner="worker", lease=timedelta(seconds=1))
                assert job is not None
                assert job.lease_expires_at > await session.scalar(select(func.clock_timestamp()))
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_worker_processes_a_job_once(database_url, tmp_path, monkeypatch):
    from sqlalchemy import update

    from app.db.models import IngestionJobStatus
    from app.workers import processing
    from app.workers.processing import process_job

    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            tenant_id, document_id = await create_document(factory)
            async with factory.begin() as session:
                version = await DocumentLifecycleService().allocate_version(
                    session, tenant_id=tenant_id, document_id=document_id
                )
                version.original_filename = "example.pdf"
                version.media_type = "application/pdf"
                version.source_object_key = f"{uuid4().hex}.pdf"
                version.content_sha256 = "a" * 64
                version.size_bytes = 1
                version.status = DocumentVersionStatus.QUEUED
                await session.flush()
                job = await enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version.id)
                job_id, version_id = job.id, version.id

            renewed = asyncio.Event()
            original_renew = processing.renew_job_claim

            async def track_renewal(*args, **kwargs):
                result = await original_renew(*args, **kwargs)
                if result is not None:
                    renewed.set()
                return result

            monkeypatch.setattr(processing, "renew_job_claim", track_renewal)
            monkeypatch.setattr(processing, "_RENEW_INTERVAL_SECONDS", 0.01)

            class Processor:
                calls = 0

                async def process_version(self, **kwargs):
                    self.calls += 1
                    await asyncio.wait_for(renewed.wait(), timeout=30)
                    assert kwargs["tenant_id"] == tenant_id
                    async with factory.begin() as session:
                        await session.execute(update(DocumentVersion).where(DocumentVersion.id == version_id).values(
                            status=DocumentVersionStatus.READY
                        ))
                        await session.execute(update(Document).where(Document.id == document_id).values(
                            published_version_id=version_id
                        ))

            class Database:
                session_factory = factory

            processor = Processor()
            assert await process_job(Database(), processor, tmp_path, tenant_id=tenant_id, job_id=job_id)
            assert not await process_job(Database(), processor, tmp_path, tenant_id=tenant_id, job_id=job_id)
            assert processor.calls == 1
            async with factory() as session:
                job = await session.get(IngestionJob, job_id)
                assert job.status is IngestionJobStatus.SUCCEEDED
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_claim_check_rejects_wrong_owner_and_expired_claim(database_url):
    from datetime import timedelta

    from sqlalchemy import update

    from app.db.jobs import claim_job
    from app.ingestion.processing import JobClaimLostError, _check_claim

    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            tenant_id, document_id = await create_document(factory)
            async with factory.begin() as session:
                version = await DocumentLifecycleService().allocate_version(
                    session, tenant_id=tenant_id, document_id=document_id
                )
                version.original_filename = "example.pdf"
                version.media_type = "application/pdf"
                version.source_object_key = f"{uuid4().hex}.pdf"
                version.content_sha256 = "a" * 64
                version.size_bytes = 1
                version.status = DocumentVersionStatus.QUEUED
                await session.flush()
                job = await enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version.id)
                job_id, version_id = job.id, version.id
            async with factory.begin() as session:
                assert await claim_job(session, job_id=job_id, owner="worker", lease=timedelta(minutes=1))
            async with factory.begin() as session:
                await _check_claim(session, tenant_id=tenant_id, document_id=document_id, version_id=version_id,
                                   job_id=job_id, owner="worker")
                with pytest.raises(JobClaimLostError):
                    await _check_claim(session, tenant_id=tenant_id, document_id=document_id, version_id=version_id,
                                       job_id=job_id, owner="wrong")
                await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(
                    lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)
                ))
                with pytest.raises(JobClaimLostError):
                    await _check_claim(session, tenant_id=tenant_id, document_id=document_id, version_id=version_id,
                                       job_id=job_id, owner="worker")
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_expired_worker_is_requeued_with_old_claim_rejected(database_url):
    from datetime import timedelta

    from sqlalchemy import update

    from app.db.jobs import claim_job, settle_expired_job
    from app.db.models import Chunk, IngestionJobStatus
    from app.ingestion.processing import JobClaimLostError, _check_claim

    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            tenant_id, document_id = await create_document(factory)
            async with factory.begin() as session:
                version = await DocumentLifecycleService().allocate_version(
                    session, tenant_id=tenant_id, document_id=document_id
                )
                version.original_filename = "example.pdf"
                version.media_type = "application/pdf"
                version.source_object_key = f"{uuid4().hex}.pdf"
                version.content_sha256 = "a" * 64
                version.size_bytes = 1
                version.status = DocumentVersionStatus.QUEUED
                await session.flush()
                job = await enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version.id)
                job_id, version_id = job.id, version.id
            async with factory.begin() as session:
                assert await claim_job(session, job_id=job_id, owner="old", lease=timedelta(minutes=1))
                assert await settle_expired_job(session, job_id=job_id) is None
                await session.execute(update(DocumentVersion).where(DocumentVersion.id == version_id).values(
                    status=DocumentVersionStatus.PROCESSING
                ))
                session.add(Chunk(tenant_id=tenant_id, document_id=document_id, document_version_id=version_id,
                                  chunk_id="old", chunk_index=0, text="old", source_name="example.pdf",
                                  page_numbers=[1], metadata_payload={}))
                await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(
                    lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)
                ))
            async with factory.begin() as session:
                recovered = await settle_expired_job(session, job_id=job_id)
                assert recovered.status is IngestionJobStatus.PENDING
                assert recovered.last_error_code == "WORKER_LOST"
                version = await session.get(DocumentVersion, version_id)
                assert version.status is DocumentVersionStatus.QUEUED
                assert await session.scalar(select(func.count()).select_from(Chunk).where(
                    Chunk.document_version_id == version_id)) == 0
                assert await session.scalar(select(func.count()).select_from(OutboxEvent).where(
                    OutboxEvent.tenant_id == tenant_id)) == 2
                await session.refresh(recovered, ["available_at"])
                assert recovered.available_at > await session.scalar(select(func.clock_timestamp()))
                with pytest.raises(JobClaimLostError):
                    await _check_claim(session, tenant_id=tenant_id, document_id=document_id, version_id=version_id,
                                       job_id=job_id, owner="old")
            async with factory.begin() as session:
                assert await settle_expired_job(session, job_id=job_id) is None
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_watching_sender_settles_expired_job(database_url):
    from datetime import timedelta
    from unittest.mock import Mock

    from sqlalchemy import update

    from app.db.jobs import claim_job
    from app.db.models import IngestionJobStatus
    from app.workers.dispatch import watch_pending

    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        stop = asyncio.Event()
        watcher = None
        try:
            tenant_id, document_id = await create_document(factory)
            async with factory.begin() as session:
                version = await DocumentLifecycleService().allocate_version(
                    session, tenant_id=tenant_id, document_id=document_id
                )
                version.original_filename = "example.pdf"
                version.media_type = "application/pdf"
                version.source_object_key = f"{uuid4().hex}.pdf"
                version.content_sha256 = "a" * 64
                version.size_bytes = 1
                version.status = DocumentVersionStatus.QUEUED
                await session.flush()
                job = await enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version.id)
                job_id = job.id
            async with factory.begin() as session:
                assert await claim_job(session, job_id=job_id, owner="old", lease=timedelta(minutes=1))
                await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(
                    lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)
                ))

            watcher = asyncio.create_task(watch_pending(factory, Mock(), stop=stop, interval=0.05))

            async def wait_for_retry():
                while True:
                    async with factory() as session:
                        job = await session.get(IngestionJob, job_id)
                        if job.status is IngestionJobStatus.PENDING and job.last_error_code == "WORKER_LOST":
                            return job
                    await asyncio.sleep(0.05)

            job = await asyncio.wait_for(wait_for_retry(), timeout=60)
            assert job.last_error_code == "WORKER_LOST"
        finally:
            stop.set()
            if watcher is not None:
                await watcher
            await engine.dispose()

    asyncio.run(check())


def test_requeue_only_resends_stale_unclaimed_tenant_jobs(database_url):
    from datetime import timedelta

    from sqlalchemy import update

    from app.db.jobs import claim_job
    from app.workers.outbox import requeue_stale_message

    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            tenant_id, document_id = await create_document(factory)
            other_tenant, _ = await create_document(factory)
            ids = {}
            async with factory.begin() as session:
                for name in ("stale", "recent", "future", "running"):
                    version = await DocumentLifecycleService().allocate_version(
                        session, tenant_id=tenant_id, document_id=document_id
                    )
                    version.original_filename = "example.pdf"
                    version.media_type = "application/pdf"
                    version.source_object_key = f"{uuid4().hex}.pdf"
                    version.content_sha256 = "a" * 64
                    version.size_bytes = 1
                    version.status = DocumentVersionStatus.QUEUED
                    await session.flush()
                    job = await enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version.id)
                    message = await session.scalar(select(OutboxEvent).where(
                        OutboxEvent.tenant_id == tenant_id, OutboxEvent.payload["job_id"].as_string() == str(job.id)
                    ))
                    ids[name] = (job.id, message.id)
                    await session.execute(update(OutboxEvent).where(OutboxEvent.id == message.id).values(
                        published_at=func.clock_timestamp() - timedelta(minutes=10 if name != "recent" else 1)
                    ))
                await session.execute(update(IngestionJob).where(IngestionJob.id == ids["future"][0]).values(
                    available_at=func.clock_timestamp() + timedelta(hours=1)
                ))
                assert await claim_job(session, job_id=ids["running"][0], owner="worker", lease=timedelta(hours=1))
                cross = OutboxEvent(tenant_id=other_tenant, event_type="document.ingestion.requested",
                                    payload={"job_id": str(ids["stale"][0])},
                                    published_at=func.clock_timestamp() - timedelta(minutes=20))
                session.add(cross)
                await session.flush()
                cross_id = cross.id

            # A worker holding the job lock must not block or race the sender.
            async with factory.begin() as locked:
                await locked.scalar(select(IngestionJob).where(IngestionJob.id == ids["stale"][0]).with_for_update())
                async with factory.begin() as sender:
                    assert not await requeue_stale_message(sender)
            async with factory.begin() as session:
                assert await requeue_stale_message(session)
            async with factory.begin() as session:
                assert not await requeue_stale_message(session)
                stale = await session.get(OutboxEvent, ids["stale"][1])
                assert stale.published_at is None
                for name in ("recent", "future", "running"):
                    other = await session.get(OutboxEvent, ids[name][1])
                    assert other.published_at is not None
                assert (await session.get(OutboxEvent, cross_id)).published_at is not None
                # Leave no unsent message for other tests using this disposable database.
                stale.published_at = func.clock_timestamp()
        finally:
            await engine.dispose()

    asyncio.run(check())

import asyncio
import os
import threading
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.jobs import claim_job, enqueue_document, retry_preindex_job
from app.db.models import (
    Chunk,
    Document,
    DocumentVersion,
    DocumentVersionStatus,
    IngestionJob,
    IngestionJobStatus,
    OutboxEvent,
    SearchWriteAttempt,
    Tenant,
)
from app.ingestion.embeddings.exceptions import EmbeddingAuthenticationError, EmbeddingUnavailableError
from app.ingestion.processing import DocumentProcessingService
from app.vector_store.exceptions import VectorStoreOperationError
from app.workers.processing import process_job


def test_only_temporary_preindex_failures_retry(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        database = SimpleNamespace(session_factory=factory)
        tenant_ids = []
        try:
            async def make_job():
                async with factory.begin() as session:
                    tenant = Tenant(name="Retry", slug=f"retry-{uuid4().hex}")
                    session.add(tenant)
                    await session.flush()
                    tenant_ids.append(tenant.id)
                    document = Document(tenant_id=tenant.id, title="Retry")
                    session.add(document)
                    await session.flush()
                    version = DocumentVersion(tenant_id=tenant.id, document_id=document.id, version_number=1,
                        status=DocumentVersionStatus.QUEUED, source_object_key=uuid4().hex + ".pdf",
                        original_filename="test.pdf", media_type="application/pdf", content_sha256="a" * 64, size_bytes=1)
                    session.add(version)
                    await session.flush()
                    job = await enqueue_document(session, tenant_id=tenant.id, document_id=document.id, version_id=version.id)
                    return tenant.id, version.id, job.id

            for failure, expected_retry in [(EmbeddingUnavailableError("temporary"), True),
                                            (EmbeddingAuthenticationError("permanent"), False)]:
                tenant_id, version_id, job_id = await make_job()
                ingestion = Mock()
                ingestion.process.side_effect = failure
                indexing = Mock()
                processor = DocumentProcessingService(database=database, ingestion_factory=lambda ingestion=ingestion: ingestion,
                                                      indexing_service=indexing)
                for attempt in range(1, 4 if expected_retry else 2):
                    with pytest.raises(type(failure)):
                        await process_job(database, processor, tmp_path, tenant_id=tenant_id, job_id=job_id)
                    async with factory.begin() as session:
                        job = await session.get(IngestionJob, job_id)
                        version = await session.get(DocumentVersion, version_id)
                        retry = expected_retry and attempt < 3
                        assert job.status is (IngestionJobStatus.PENDING if retry else IngestionJobStatus.FAILED)
                        assert version.status is (DocumentVersionStatus.QUEUED if retry else DocumentVersionStatus.FAILED)
                        if retry:
                            assert job.available_at > await session.scalar(select(func.clock_timestamp()))
                            await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(
                                available_at=func.clock_timestamp()))
                indexing.index.assert_not_called()
            tenant_id, version_id, job_id = await make_job()
            async with factory.begin() as session:
                job = await claim_job(session, job_id=job_id, owner="owner", lease=timedelta(minutes=2))
                version = await session.get(DocumentVersion, version_id)
                version.status = DocumentVersionStatus.FAILED
                await session.flush()
                assert await retry_preindex_job(session, job_id=job_id, owner="other") is None
                assert await retry_preindex_job(session, job_id=job_id, owner="other", allow_saved_chunks=True) is None
                session.add(Chunk(tenant_id=tenant_id, document_id=job.document_id, document_version_id=version_id,
                                  chunk_id="saved", chunk_index=0, text="text", source_name="test.pdf",
                                  page_numbers=[], metadata_payload={}))
                await session.flush()
                assert await retry_preindex_job(session, job_id=job_id, owner="owner") is None
            tenant_id, version_id, job_id = await make_job()
            chunk = SimpleNamespace(chunk_id="ready", chunk_index=0, text="text", source_name="test.pdf",
                                    page_numbers=[], metadata={})
            ingestion = Mock()
            ingestion.process.return_value = SimpleNamespace(
                embedded_document=SimpleNamespace(chunks=[SimpleNamespace(chunk=chunk)]))
            indexing = Mock()
            processor = DocumentProcessingService(database=database, ingestion_factory=lambda: ingestion,
                                                  indexing_service=indexing)
            assert await process_job(database, processor, tmp_path, tenant_id=tenant_id, job_id=job_id)
            async with factory.begin() as session:
                version = await session.get(DocumentVersion, version_id)
                assert version.status is DocumentVersionStatus.READY
                assert version.search_write_id is not None and version.search_write_id != version_id
                assert indexing.index.call_args.kwargs["version_id"] == str(version.search_write_id)
            tenant_id, version_id, job_id = await make_job()
            indexing = Mock()
            indexing.index.side_effect = [VectorStoreOperationError("write failed"), None]
            processor = DocumentProcessingService(database=database, ingestion_factory=lambda: ingestion,
                                                  indexing_service=indexing)
            with pytest.raises(VectorStoreOperationError):
                await process_job(database, processor, tmp_path, tenant_id=tenant_id, job_id=job_id)
            async with factory.begin() as session:
                job = await session.get(IngestionJob, job_id)
                version = await session.get(DocumentVersion, version_id)
                assert job.status is IngestionJobStatus.PENDING
                assert version.status is DocumentVersionStatus.QUEUED
                assert await session.scalar(select(func.count()).select_from(Chunk).where(
                    Chunk.document_version_id == version_id)) == 0
                await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(
                    available_at=func.clock_timestamp()))
            assert await process_job(database, processor, tmp_path, tenant_id=tenant_id, job_id=job_id)
            write_ids = [call.kwargs["version_id"] for call in indexing.index.call_args_list]
            assert write_ids[0] != write_ids[1]
            async with factory.begin() as session:
                version = await session.get(DocumentVersion, version_id)
                assert str(version.search_write_id) == write_ids[1]
                recorded = (await session.scalars(select(SearchWriteAttempt).where(
                    SearchWriteAttempt.document_version_id == version_id))).all()
                assert {str(attempt.id) for attempt in recorded} == set(write_ids)
            from app.workers.search_cleanup import cleanup_one

            store = Mock()
            started, release = threading.Event(), threading.Event()
            def wait_for_release(**_kwargs):
                started.set()
                assert release.wait(timeout=10)
            store.delete_attempt.side_effect = wait_for_release
            active_tenant, active_version, active_job = await make_job()
            async with factory.begin() as session:
                active = await claim_job(session, job_id=active_job, owner="active", lease=timedelta(minutes=2))
                session.add(SearchWriteAttempt(id=uuid4(), tenant_id=active_tenant, document_id=active.document_id,
                    document_version_id=active_version, job_id=active_job, owner="active"))
            first_cleanup = asyncio.create_task(cleanup_one(factory, store))
            assert await asyncio.to_thread(started.wait, 10)
            assert not await cleanup_one(factory, store)
            release.set()
            assert await first_cleanup
            store.delete_attempt.side_effect = None
            assert store.delete_attempt.call_args.kwargs == {
                "tenant_id": str(tenant_id), "document_id": str(recorded[0].document_id), "version_id": write_ids[0],
            }
            assert not await cleanup_one(factory, store)
            async with factory.begin() as session:
                await session.execute(update(SearchWriteAttempt).where(SearchWriteAttempt.id == UUID(write_ids[0])).values(
                    next_cleanup_at=func.clock_timestamp()))
            store.delete_attempt.side_effect = VectorStoreOperationError("unavailable")
            with pytest.raises(VectorStoreOperationError):
                await cleanup_one(factory, store)
            store.delete_attempt.side_effect = None
            assert await cleanup_one(factory, store)
            assert store.delete_attempt.call_count == 3
            from qdrant_client import QdrantClient

            from app.config import Settings
            from app.ingestion.chunking.schemas import DocumentChunk
            from app.ingestion.embeddings.schemas import EmbeddedChunk, EmbeddedDocument
            from app.vector_store.qdrant.collection import QdrantCollectionManager
            from app.vector_store.qdrant.store import QdrantVectorStore

            client = QdrantClient(":memory:")
            manager = Mock()
            manager.get_client.return_value = client
            settings = Settings(_env_file=None)
            actual_store = QdrantVectorStore(manager, QdrantCollectionManager(manager, settings), settings)
            vector = EmbeddedDocument(model_name="test", chunks=(EmbeddedChunk(
                chunk=DocumentChunk(chunk_id="c", chunk_index=0, text="test", source_name="a.pdf",
                                    page_numbers=(1,), metadata={"source_format": "pdf"}), vector=(1.0, 0.0)),))
            try:
                for write_id in write_ids:
                    actual_store.upsert_document(vector, tenant_id=str(tenant_id), document_id=str(recorded[0].document_id),
                                                 version_id=write_id)
                for _ in range(2):
                    async with factory.begin() as session:
                        await session.execute(update(SearchWriteAttempt).where(
                            SearchWriteAttempt.id == UUID(write_ids[0])).values(next_cleanup_at=func.clock_timestamp()))
                    assert await cleanup_one(factory, actual_store)
                    assert actual_store.search((1.0, 0.0), tenant_id=str(tenant_id),
                                               document_id=str(recorded[0].document_id), version_id=write_ids[0]) == []
                    assert actual_store.search((1.0, 0.0), tenant_id=str(tenant_id),
                                               document_id=str(recorded[0].document_id), version_id=write_ids[1])
                    actual_store.upsert_document(vector, tenant_id=str(tenant_id),
                                                 document_id=str(recorded[0].document_id), version_id=write_ids[0])
            finally:
                client.close()
        finally:
            async with factory.begin() as session:
                await session.execute(update(Document).where(Document.tenant_id.in_(tenant_ids)).values(
                    published_version_id=None))
                for model in (OutboxEvent, SearchWriteAttempt, IngestionJob, Chunk, DocumentVersion, Document, Tenant):
                    column = model.id if model is Tenant else model.tenant_id
                    await session.execute(delete(model).where(column.in_(tenant_ids)))
            await engine.dispose()

    asyncio.run(check())

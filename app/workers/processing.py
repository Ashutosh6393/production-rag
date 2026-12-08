import asyncio
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.db.jobs import claim_job, complete_job, fail_job, renew_job_claim, retry_preindex_job, retry_unstarted_job
from app.db.lifecycle import DocumentLifecycleError, DocumentLifecycleService
from app.db.models import DocumentVersion, DocumentVersionStatus, IngestionJob
from app.db.session import Database
from app.ingestion.embeddings.exceptions import EmbeddingProviderError
from app.ingestion.processing import DocumentProcessingService, JobClaimLostError, _check_claim
from app.storage.s3 import S3Storage
from app.vector_store.exceptions import VectorStoreError, VectorStoreOperationError

_LEASE = timedelta(hours=1)
_RENEW_INTERVAL_SECONDS = 20 * 60


async def _renew_until_stopped(database: Database, job_id: UUID, owner: str, stop: asyncio.Event) -> bool:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=_RENEW_INTERVAL_SECONDS)
            return True
        except TimeoutError:
            pass
        try:
            async with database.session_factory.begin() as session:
                renewed = await renew_job_claim(session, job_id=job_id, owner=owner, lease=_LEASE)
                if renewed is None:
                    return False
        except Exception:  # noqa: BLE001 - A failed renewal must prevent reporting success.
            return False
    return True


async def process_job(
    database: Database,
    processor: DocumentProcessingService,
    upload_directory: Path,
    *,
    tenant_id: UUID,
    job_id: UUID,
    s3_storage: S3Storage | None = None,
) -> bool:
    """Process one tenant-owned job if it can be claimed."""
    owner = uuid4().hex
    async with database.session_factory.begin() as session:
        result = await session.execute(
            select(IngestionJob, DocumentVersion)
            .join(DocumentVersion, IngestionJob.document_version_id == DocumentVersion.id)
            .where(IngestionJob.id == job_id, IngestionJob.tenant_id == tenant_id)
        )
        row = result.one_or_none()
        if row is None:
            return False
        job, version = row
        if not isinstance(version.source_object_key, str) or not version.source_object_key:
            raise ValueError("Invalid source path.")
        s3_key = None
        source = None
        if version.source_object_key.startswith("s3://"):
            if s3_storage is None:
                raise ValueError("S3 storage is required for this source.")
            s3_key = s3_storage.key_from_reference(version.source_object_key)
        else:
            root = upload_directory.resolve()
            source = (root / version.source_object_key).resolve()
            if source.parent != root:
                raise ValueError("Invalid source path.")
        claimed = await claim_job(session, job_id=job_id, owner=owner, lease=_LEASE)
        if claimed is None:
            return False
        document_id, version_id, source_name = job.document_id, version.id, version.original_filename

    stop = asyncio.Event()
    renewal = asyncio.create_task(_renew_until_stopped(database, job_id, owner, stop))
    started = False

    async def process(path: Path) -> None:
        nonlocal started
        started = True
        await processor.process_version(
            tenant_id=tenant_id,
            document_id=document_id,
            version_id=version_id,
            source_path=path,
            source_name=source_name,
            claim_job_id=job_id,
            claim_owner=owner,
        )

    try:
        if s3_key is not None and s3_storage is not None:
            await s3_storage.process_materialized(s3_key, process)
        elif source is not None:
            await process(source)
        else:
            raise ValueError("Invalid source path.")
    except Exception as error:
        try:
            async with database.session_factory.begin() as session:
                retried = None
                if not started:
                    retried = await retry_unstarted_job(session, job_id=job_id, owner=owner)
                    if retried is None:
                        await _check_claim(session, tenant_id=tenant_id, document_id=document_id, version_id=version_id,
                                           job_id=job_id, owner=owner)
                        await DocumentLifecycleService().transition_version(
                            session, tenant_id=tenant_id, version_id=version_id,
                            target_status=DocumentVersionStatus.FAILED
                        )
                elif isinstance(error, EmbeddingProviderError) and error.retryable:
                    retried = await retry_preindex_job(session, job_id=job_id, owner=owner)
                elif isinstance(error, VectorStoreOperationError) or (
                    isinstance(error, VectorStoreError) and error.retryable
                ):
                    retried = await retry_preindex_job(session, job_id=job_id, owner=owner, allow_saved_chunks=True)
                if retried is None:
                    recorded = await fail_job(session, job_id=job_id, owner=owner, error_code="PROCESSING_FAILED")
                    if recorded is None:
                        error.add_note("The job failure could not be recorded.")
        except (SQLAlchemyError, ValueError, DocumentLifecycleError, JobClaimLostError):
            error.add_note("The job failure could not be recorded.")
        raise
    finally:
        stop.set()
        renewal_succeeded = await renewal

    if not renewal_succeeded:
        raise RuntimeError("The job claim could not be renewed.")

    async with database.session_factory.begin() as session:
        completed = await complete_job(session, job_id=job_id, owner=owner)
        if completed is None:
            raise RuntimeError("The job claim expired or the version was not published.")
    return True

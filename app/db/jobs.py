from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Chunk,
    Document,
    DocumentVersion,
    DocumentVersionStatus,
    IngestionJob,
    IngestionJobStatus,
    OutboxEvent,
)


async def enqueue_document(
    session: AsyncSession, *, tenant_id: UUID, document_id: UUID, version_id: UUID, retry: bool = False
) -> IngestionJob:
    """Save a job and its outgoing message in the caller's transaction."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before enqueueing a document.")

    version = await session.scalar(
        select(DocumentVersion).where(
            DocumentVersion.tenant_id == tenant_id,
            DocumentVersion.document_id == document_id,
            DocumentVersion.id == version_id,
        ).with_for_update()
    )
    if version is None or version.status is not DocumentVersionStatus.QUEUED:
        raise ValueError("A queued document version belonging to the tenant is required.")

    existing_jobs = (
        select(IngestionJob).where(
            IngestionJob.tenant_id == tenant_id,
            IngestionJob.document_id == document_id,
            IngestionJob.document_version_id == version_id,
        )
    )
    if retry:
        existing_jobs = existing_jobs.where(
            IngestionJob.status.in_((IngestionJobStatus.PENDING, IngestionJobStatus.RUNNING))
        )
    existing = await session.scalar(existing_jobs)
    if existing is not None:
        return existing

    job = IngestionJob(id=uuid4(), tenant_id=tenant_id, document_id=document_id, document_version_id=version_id)
    session.add(job)
    session.add(OutboxEvent(tenant_id=tenant_id, event_type="document.ingestion.requested", payload={"job_id": str(job.id)}))
    await session.flush()
    return job


async def cancel_pending_document_jobs(session: AsyncSession, *, tenant_id: UUID, document_id: UUID) -> int:
    """Cancel queued work for an archived document inside its archive transaction."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before cancelling document jobs.")
    rows = (await session.execute(
        select(IngestionJob, DocumentVersion)
        .join(DocumentVersion, DocumentVersion.id == IngestionJob.document_version_id)
        .where(
            IngestionJob.tenant_id == tenant_id,
            IngestionJob.document_id == document_id,
            IngestionJob.status == IngestionJobStatus.PENDING,
        )
        .with_for_update(of=(IngestionJob, DocumentVersion))
    )).all()
    for job, version in rows:
        job.status = IngestionJobStatus.CANCELLED
        job.completed_at = func.clock_timestamp()
        if version.status == DocumentVersionStatus.QUEUED:
            version.status = DocumentVersionStatus.CANCELLED
    await session.flush()
    return len(rows)



async def claim_job(
    session: AsyncSession, *, job_id: UUID, owner: str, lease: timedelta
) -> IngestionJob | None:
    """Claim available work once, inside the caller's transaction."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before claiming a job.")
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 255:
        raise ValueError("owner must be a nonblank string of at most 255 characters.")
    if not isinstance(lease, timedelta) or lease <= timedelta(0):
        raise ValueError("lease must be a positive duration.")

    return await session.scalar(
        update(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            select(Document.id).where(
                Document.id == IngestionJob.document_id,
                Document.tenant_id == IngestionJob.tenant_id,
                Document.archived_at.is_(None),
            ).exists(),
            IngestionJob.status == IngestionJobStatus.PENDING,
            IngestionJob.available_at <= func.clock_timestamp(),
            IngestionJob.attempt_count < IngestionJob.max_attempts,
        )
        .values(
            status=IngestionJobStatus.RUNNING,
            attempt_count=IngestionJob.attempt_count + 1,
            started_at=func.clock_timestamp(),
            heartbeat_at=func.clock_timestamp(),
            lease_owner=owner,
            lease_expires_at=func.clock_timestamp() + lease,
        )
        .returning(IngestionJob)
    )

async def renew_job_claim(
    session: AsyncSession, *, job_id: UUID, owner: str, lease: timedelta
) -> IngestionJob | None:
    """Renew only a live claim owned by this worker."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before renewing a job claim.")
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 255:
        raise ValueError("owner must be a nonblank string of at most 255 characters.")
    if not isinstance(lease, timedelta) or lease <= timedelta(0):
        raise ValueError("lease must be a positive duration.")

    return await session.scalar(
        update(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.status == IngestionJobStatus.RUNNING,
            IngestionJob.lease_owner == owner,
            IngestionJob.lease_expires_at > func.clock_timestamp(),
        )
        .values(heartbeat_at=func.clock_timestamp(), lease_expires_at=func.clock_timestamp() + lease)
        .returning(IngestionJob)
    )


async def complete_job(session: AsyncSession, *, job_id: UUID, owner: str) -> IngestionJob | None:
    """Complete an owned job only after its document version is published."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before completing a job.")
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 255:
        raise ValueError("owner must be a nonblank string of at most 255 characters.")

    published = (
        select(Document.id)
        .join(DocumentVersion, Document.published_version_id == DocumentVersion.id)
        .where(
            Document.id == IngestionJob.document_id,
            Document.tenant_id == IngestionJob.tenant_id,
            DocumentVersion.id == IngestionJob.document_version_id,
            DocumentVersion.status == DocumentVersionStatus.READY,
        )
        .exists()
    )
    return await session.scalar(
        update(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.status == IngestionJobStatus.RUNNING,
            IngestionJob.lease_owner == owner,
            IngestionJob.lease_expires_at > func.clock_timestamp(),
            published,
        )
        .values(
            status=IngestionJobStatus.SUCCEEDED,
            completed_at=func.clock_timestamp(),
            lease_owner=None,
            lease_expires_at=None,
        )
        .returning(IngestionJob)
    )

async def fail_job(session: AsyncSession, *, job_id: UUID, owner: str, error_code: str) -> IngestionJob | None:
    """Record a failed version for the worker holding its live claim."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before failing a job.")
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 255:
        raise ValueError("owner must be a nonblank string of at most 255 characters.")
    if not isinstance(error_code, str) or not error_code.strip() or len(error_code) > 100:
        raise ValueError("error_code must be a nonblank string of at most 100 characters.")

    failed_version = select(DocumentVersion.id).where(
        DocumentVersion.id == IngestionJob.document_version_id,
        DocumentVersion.document_id == IngestionJob.document_id,
        DocumentVersion.tenant_id == IngestionJob.tenant_id,
        DocumentVersion.status == DocumentVersionStatus.FAILED,
    ).exists()
    return await session.scalar(
        update(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.status == IngestionJobStatus.RUNNING,
            IngestionJob.lease_owner == owner,
            IngestionJob.lease_expires_at > func.clock_timestamp(),
            failed_version,
        )
        .values(
            status=IngestionJobStatus.FAILED,
            completed_at=func.clock_timestamp(),
            lease_owner=None,
            lease_expires_at=None,
            last_error_code=error_code,
        )
        .returning(IngestionJob)
    )


async def retry_unstarted_job(session: AsyncSession, *, job_id: UUID, owner: str) -> IngestionJob | None:
    """Requeue a live claim only before document processing has started."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before retrying a job.")
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 255:
        raise ValueError("owner must be a nonblank string of at most 255 characters.")

    queued_version = select(DocumentVersion.id).where(
        DocumentVersion.id == IngestionJob.document_version_id,
        DocumentVersion.document_id == IngestionJob.document_id,
        DocumentVersion.tenant_id == IngestionJob.tenant_id,
        DocumentVersion.status == DocumentVersionStatus.QUEUED,
    ).exists()
    job = await session.scalar(
        update(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.status == IngestionJobStatus.RUNNING,
            IngestionJob.lease_owner == owner,
            IngestionJob.lease_expires_at > func.clock_timestamp(),
            IngestionJob.attempt_count < IngestionJob.max_attempts,
            queued_version,
        )
        .values(
            status=IngestionJobStatus.PENDING,
            available_at=func.clock_timestamp() + func.make_interval(0, 0, 0, 0, 0, 0, IngestionJob.attempt_count * 30),
            started_at=None,
            heartbeat_at=None,
            lease_owner=None,
            lease_expires_at=None,
            last_error_code="DOWNLOAD_FAILED",
            last_error_message=None,
        )
        .returning(IngestionJob)
    )
    if job is None:
        return None
    session.add(OutboxEvent(tenant_id=job.tenant_id, event_type="document.ingestion.requested",
                            payload={"job_id": str(job.id)}))
    await session.flush()
    return job


async def retry_preindex_job(
    session: AsyncSession, *, job_id: UUID, owner: str, allow_saved_chunks: bool = False,
) -> IngestionJob | None:
    """Retry a failed version, optionally clearing chunks after an isolated write."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before retrying a job.")
    chunks_exist = select(Chunk.id).where(Chunk.document_version_id == DocumentVersion.id).exists()
    row = (await session.execute(
        select(IngestionJob, DocumentVersion)
        .join(DocumentVersion, IngestionJob.document_version_id == DocumentVersion.id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.status == IngestionJobStatus.RUNNING,
            IngestionJob.lease_owner == owner,
            IngestionJob.lease_expires_at > func.clock_timestamp(),
            IngestionJob.attempt_count < IngestionJob.max_attempts,
            DocumentVersion.tenant_id == IngestionJob.tenant_id,
            DocumentVersion.document_id == IngestionJob.document_id,
            DocumentVersion.status == DocumentVersionStatus.FAILED,
            Document.published_version_id.is_distinct_from(DocumentVersion.id),
            Document.tenant_id == DocumentVersion.tenant_id,
            *([] if allow_saved_chunks else [~chunks_exist]),
        ).with_for_update(of=IngestionJob)
    )).one_or_none()
    if row is None:
        return None
    _, version = row
    if allow_saved_chunks:
        await session.execute(delete(Chunk).where(
            Chunk.tenant_id == version.tenant_id,
            Chunk.document_id == version.document_id,
            Chunk.document_version_id == version.id,
        ))
    version.status = DocumentVersionStatus.QUEUED
    await session.flush()
    job = await retry_unstarted_job(session, job_id=job_id, owner=owner)
    if job is None:
        raise ValueError("The job claim expired while retrying.")
    job.last_error_code = "PROCESSING_FAILED"
    return job


async def settle_expired_job(session: AsyncSession, *, job_id: UUID) -> IngestionJob | None:
    """Settle abandoned work, retrying isolated attempts when possible."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before settling a job.")
    result = await session.execute(
        select(IngestionJob, DocumentVersion, Document)
        .join(DocumentVersion, IngestionJob.document_version_id == DocumentVersion.id)
        .join(Document, IngestionJob.document_id == Document.id)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.status == IngestionJobStatus.RUNNING,
            IngestionJob.lease_expires_at <= func.clock_timestamp(),
        )
        .with_for_update(of=IngestionJob)
    )
    row = result.one_or_none()
    if row is None:
        return None
    job, version, document = row
    if version.status is DocumentVersionStatus.READY and document.published_version_id == version.id:
        job.status = IngestionJobStatus.SUCCEEDED
    elif version.status is DocumentVersionStatus.CANCELLED:
        job.status = IngestionJobStatus.CANCELLED
    elif (
        job.attempt_count is not None and job.max_attempts is not None
        and job.attempt_count < job.max_attempts
        and version.status in {DocumentVersionStatus.QUEUED, DocumentVersionStatus.PROCESSING,
                               DocumentVersionStatus.INDEXING, DocumentVersionStatus.FAILED}
        and document.published_version_id != version.id and document.archived_at is None
    ):
        await session.execute(delete(Chunk).where(
            Chunk.tenant_id == job.tenant_id,
            Chunk.document_id == job.document_id,
            Chunk.document_version_id == version.id,
        ))
        version.status = DocumentVersionStatus.QUEUED
        job.status = IngestionJobStatus.PENDING
        job.available_at = func.clock_timestamp() + func.make_interval(0, 0, 0, 0, 0, 0, job.attempt_count * 30)
        job.started_at = None
        job.heartbeat_at = None
        job.completed_at = None
        job.last_error_code = "WORKER_LOST"
        job.last_error_message = None
        job.lease_owner = None
        job.lease_expires_at = None
        session.add(OutboxEvent(tenant_id=job.tenant_id, event_type="document.ingestion.requested",
                                payload={"job_id": str(job.id)}))
        await session.flush()
        return job
    else:
        if version.status not in {DocumentVersionStatus.READY, DocumentVersionStatus.FAILED}:
            version.status = DocumentVersionStatus.FAILED
        job.status = IngestionJobStatus.FAILED
        job.last_error_code = "WORKER_LOST"
    job.completed_at = func.clock_timestamp()
    job.lease_owner = None
    job.lease_expires_at = None
    await session.flush()
    return job

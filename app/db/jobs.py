from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DocumentVersion, DocumentVersionStatus, IngestionJob, OutboxEvent


async def enqueue_document(
    session: AsyncSession, *, tenant_id: UUID, document_id: UUID, version_id: UUID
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

    existing = await session.scalar(
        select(IngestionJob).where(
            IngestionJob.tenant_id == tenant_id,
            IngestionJob.document_id == document_id,
            IngestionJob.document_version_id == version_id,
        )
    )
    if existing is not None:
        return existing

    job = IngestionJob(id=uuid4(), tenant_id=tenant_id, document_id=document_id, document_version_id=version_id)
    session.add(job)
    session.add(OutboxEvent(tenant_id=tenant_id, event_type="document.ingestion.requested", payload={"job_id": str(job.id)}))
    await session.flush()
    return job


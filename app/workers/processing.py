from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.db.jobs import claim_job, complete_job, fail_job
from app.db.models import DocumentVersion, IngestionJob
from app.db.session import Database
from app.ingestion.processing import DocumentProcessingService


async def process_job(
    database: Database,
    processor: DocumentProcessingService,
    upload_directory: Path,
    *,
    tenant_id: UUID,
    job_id: UUID,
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
        root = upload_directory.resolve()
        if not isinstance(version.source_object_key, str) or not version.source_object_key:
            raise ValueError("Invalid source path.")
        source = (root / version.source_object_key).resolve()
        if source.parent != root:
            raise ValueError("Invalid source path.")
        # shortcut: claims expire after one hour, add renewal before enabling long-running workers.
        claimed = await claim_job(session, job_id=job_id, owner=owner, lease=timedelta(hours=1))
        if claimed is None:
            return False
        document_id, version_id, source_name = job.document_id, version.id, version.original_filename

    try:
        await processor.process_version(
            tenant_id=tenant_id,
            document_id=document_id,
            version_id=version_id,
            source_path=source,
            source_name=source_name,
        )
    except Exception as error:
        try:
            async with database.session_factory.begin() as session:
                recorded = await fail_job(session, job_id=job_id, owner=owner, error_code="PROCESSING_FAILED")
                if recorded is None:
                    error.add_note("The job failure could not be recorded.")
        except (SQLAlchemyError, ValueError):
            error.add_note("The job failure could not be recorded.")
        raise

    async with database.session_factory.begin() as session:
        completed = await complete_job(session, job_id=job_id, owner=owner)
        if completed is None:
            raise RuntimeError("The job claim expired or the version was not published.")
    return True

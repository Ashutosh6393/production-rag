import asyncio
from collections.abc import Callable
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.lifecycle import DocumentLifecycleError, DocumentLifecycleService
from app.db.models.chunk import Chunk
from app.db.models.enums import DocumentVersionStatus, IngestionJobStatus
from app.db.models.ingestion_job import IngestionJob
from app.db.models.search_write_attempt import SearchWriteAttempt
from app.db.session import Database
from app.indexing.service import IndexingService
from app.ingestion.service import IngestionService


class JobClaimLostError(RuntimeError):
    """Raised when a worker no longer owns a live job claim."""


async def _check_claim(
    session: AsyncSession, *, tenant_id: UUID, document_id: UUID, version_id: UUID,
    job_id: UUID | None, owner: str | None,
) -> None:
    if job_id is None:
        return
    job = await session.scalar(
        select(IngestionJob.id).where(
            IngestionJob.id == job_id,
            IngestionJob.tenant_id == tenant_id,
            IngestionJob.document_id == document_id,
            IngestionJob.document_version_id == version_id,
            IngestionJob.status == IngestionJobStatus.RUNNING,
            IngestionJob.lease_owner == owner,
            IngestionJob.lease_expires_at > func.clock_timestamp(),
        ).with_for_update()
    )
    if job is None:
        raise JobClaimLostError("The job claim is no longer valid.")


class DocumentProcessingService:
    """Process a queued document and publish its version after vector checks pass."""

    def __init__(
        self,
        *,
        database: Database,
        ingestion_factory: Callable[[], IngestionService],
        indexing_service: IndexingService,
        lifecycle_service: DocumentLifecycleService | None = None,
    ) -> None:
        if database is None or ingestion_factory is None or indexing_service is None:
            raise TypeError("database, ingestion_factory, and indexing_service are required")
        self._database = database
        self._ingestion_factory = ingestion_factory
        self._indexing_service = indexing_service
        self._lifecycle_service = lifecycle_service or DocumentLifecycleService()

    async def process_version(
        self,
        *,
        tenant_id: UUID,
        document_id: UUID,
        version_id: UUID,
        source_path: Path,
        source_name: str | None = None,
        claim_job_id: UUID | None = None,
        claim_owner: str | None = None,
        fresh_search_write: bool = False,
    ) -> None:
        """Extract, store, index, verify, and publish one uploaded document version."""
        if (claim_job_id is None) != (claim_owner is None):
            raise ValueError("Both claim job ID and owner are required.")
        if claim_job_id is not None and (
            not isinstance(claim_job_id, UUID) or not isinstance(claim_owner, str) or not claim_owner.strip()
        ):
            raise ValueError("Invalid job claim.")
        lifecycle = self._lifecycle_service
        search_write_id = uuid4() if claim_job_id is not None or fresh_search_write else version_id
        claim = {"tenant_id": tenant_id, "document_id": document_id, "version_id": version_id,
                 "job_id": claim_job_id, "owner": claim_owner}
        try:
            async with self._database.session_factory.begin() as session:
                await _check_claim(session, **claim)
                await lifecycle.transition_version(
                    session,
                    tenant_id=tenant_id,
                    version_id=version_id,
                    target_status=DocumentVersionStatus.PROCESSING,
                )

            ingestion_service = self._ingestion_factory()
            ingestion = await asyncio.to_thread(
                ingestion_service.process,
                source_path,
                source_name=source_name,
            )

            async with self._database.session_factory.begin() as session:
                await _check_claim(session, **claim)
                if claim_job_id is not None:
                    session.add(SearchWriteAttempt(
                        id=search_write_id, tenant_id=tenant_id, document_id=document_id,
                        document_version_id=version_id, job_id=claim_job_id, owner=claim_owner,
                    ))
                for item in ingestion.embedded_document.chunks:
                    chunk = item.chunk
                    session.add(
                        Chunk(
                            tenant_id=tenant_id,
                            document_id=document_id,
                            document_version_id=version_id,
                            chunk_id=chunk.chunk_id,
                            chunk_index=chunk.chunk_index,
                            text=chunk.text,
                            source_name=chunk.source_name,
                            page_numbers=list(chunk.page_numbers),
                            metadata_payload=chunk.metadata,
                        )
                    )
                await session.flush()
                await lifecycle.transition_version(
                    session,
                    tenant_id=tenant_id,
                    version_id=version_id,
                    target_status=DocumentVersionStatus.INDEXING,
                )

            await asyncio.to_thread(
                self._indexing_service.index,
                ingestion.embedded_document,
                tenant_id=str(tenant_id),
                document_id=str(document_id),
                version_id=str(search_write_id),
            )

            async with self._database.session_factory.begin() as session:
                await _check_claim(session, **claim)
                version = await lifecycle.transition_version(
                    session,
                    tenant_id=tenant_id,
                    version_id=version_id,
                    target_status=DocumentVersionStatus.READY,
                )
                if search_write_id != version_id:
                    version.search_write_id = search_write_id
                await lifecycle.publish_version(
                    session,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    version_id=version_id,
                )
        except JobClaimLostError:
            raise
        except Exception as error:
            try:
                async with self._database.session_factory.begin() as session:
                    await _check_claim(session, **claim)
                    await lifecycle.transition_version(
                        session,
                        tenant_id=tenant_id,
                        version_id=version_id,
                        target_status=DocumentVersionStatus.FAILED,
                    )
            except (DocumentLifecycleError, SQLAlchemyError, JobClaimLostError):
                error.add_note("The version could not be marked FAILED after processing stopped.")
            raise

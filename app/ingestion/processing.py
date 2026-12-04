import asyncio
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.db.lifecycle import DocumentLifecycleError, DocumentLifecycleService
from app.db.models.chunk import Chunk
from app.db.models.enums import DocumentVersionStatus
from app.db.session import Database
from app.indexing.service import IndexingService
from app.ingestion.service import IngestionService


class DocumentProcessingService:
    """Process a queued PDF and publish its version after vector checks pass."""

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
    ) -> None:
        """Extract, store, index, verify, and publish one uploaded PDF version."""
        lifecycle = self._lifecycle_service
        try:
            async with self._database.session_factory.begin() as session:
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
                version_id=str(version_id),
            )

            async with self._database.session_factory.begin() as session:
                await lifecycle.transition_version(
                    session,
                    tenant_id=tenant_id,
                    version_id=version_id,
                    target_status=DocumentVersionStatus.READY,
                )
                await lifecycle.publish_version(
                    session,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    version_id=version_id,
                )
        except Exception as error:
            try:
                async with self._database.session_factory.begin() as session:
                    await lifecycle.transition_version(
                        session,
                        tenant_id=tenant_id,
                        version_id=version_id,
                        target_status=DocumentVersionStatus.FAILED,
                    )
            except (DocumentLifecycleError, SQLAlchemyError):
                error.add_note("The version could not be marked FAILED after processing stopped.")
            raise

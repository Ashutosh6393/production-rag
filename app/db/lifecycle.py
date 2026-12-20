from typing import ClassVar
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.chunk import Chunk
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.enums import DocumentVersionStatus


class DocumentLifecycleError(RuntimeError):
    """Raised when a document lifecycle operation is not allowed."""


class DocumentLifecycleNotFoundError(DocumentLifecycleError):
    """Raised when a tenant-owned document or version does not exist."""


class DocumentLifecycleService:
    """Change document version state inside a caller-owned transaction."""

    _ALLOWED_TRANSITIONS: ClassVar[dict[DocumentVersionStatus, set[DocumentVersionStatus]]] = {
        DocumentVersionStatus.UPLOADING: {
            DocumentVersionStatus.QUEUED,
            DocumentVersionStatus.FAILED,
            DocumentVersionStatus.CANCELLED,
        },
        DocumentVersionStatus.QUEUED: {
            DocumentVersionStatus.PROCESSING,
            DocumentVersionStatus.FAILED,
            DocumentVersionStatus.CANCELLED,
        },
        DocumentVersionStatus.PROCESSING: {
            DocumentVersionStatus.INDEXING,
            DocumentVersionStatus.FAILED,
            DocumentVersionStatus.CANCELLED,
        },
        DocumentVersionStatus.INDEXING: {
            DocumentVersionStatus.READY,
            DocumentVersionStatus.FAILED,
            DocumentVersionStatus.CANCELLED,
        },
        DocumentVersionStatus.READY: set(),
        DocumentVersionStatus.FAILED: set(),
        DocumentVersionStatus.CANCELLED: set(),
    }

    async def allocate_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: UUID,
        document_id: UUID,
    ) -> DocumentVersion:
        """Create the next uploading version while holding its document lock."""
        self._require_transaction(session)
        self._validate_uuid(tenant_id, "tenant_id")
        self._validate_uuid(document_id, "document_id")

        document = await session.scalar(
            select(Document)
            .where(Document.tenant_id == tenant_id, Document.id == document_id)
            .with_for_update()
        )
        if document is None:
            raise DocumentLifecycleNotFoundError("The tenant-owned document was not found.")

        last_version_number = await session.scalar(
            select(func.max(DocumentVersion.version_number)).where(DocumentVersion.document_id == document_id)
        )
        version = DocumentVersion(
            tenant_id=tenant_id,
            document_id=document_id,
            version_number=(last_version_number or 0) + 1,
            status=DocumentVersionStatus.UPLOADING,
        )
        session.add(version)
        await session.flush()
        return version

    async def transition_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: UUID,
        version_id: UUID,
        target_status: DocumentVersionStatus,
    ) -> DocumentVersion:
        """Move a version to its next allowed status without committing.

        Callers must verify the external index before moving a version to READY.
        """
        self._validate_uuid(tenant_id, "tenant_id")
        self._validate_uuid(version_id, "version_id")
        if not isinstance(target_status, DocumentVersionStatus):
            raise TypeError("target_status must be a DocumentVersionStatus.")
        self._require_transaction(session)

        version = await session.scalar(
            select(DocumentVersion).where(
                DocumentVersion.tenant_id == tenant_id,
                DocumentVersion.id == version_id,
            )
        )
        if version is None:
            raise DocumentLifecycleNotFoundError("The tenant-owned document version was not found.")

        if target_status not in self._ALLOWED_TRANSITIONS[version.status]:
            raise DocumentLifecycleError(
                f"Cannot change document version from {version.status.value} to {target_status.value}."
            )

        if target_status is DocumentVersionStatus.QUEUED and not self._has_source_details(version):
            raise DocumentLifecycleError("Complete source details are required before queueing a version.")

        version.status = target_status
        await session.flush()
        return version

    async def requeue_failed_version(
        self, session: AsyncSession, *, document: Document, version: DocumentVersion
    ) -> None:
        """Clear partial chunks from a failed version of a locked document."""
        self._require_transaction(session)
        if (document.archived_at is not None or document.published_version_id == version.id
                or document.tenant_id != version.tenant_id or document.id != version.document_id
                or version.status is not DocumentVersionStatus.FAILED or not self._has_source_details(version)):
            raise DocumentLifecycleError("Only an unpublished failed upload with its saved source can be retried.")

        await session.execute(delete(Chunk).where(
            Chunk.tenant_id == version.tenant_id,
            Chunk.document_id == version.document_id,
            Chunk.document_version_id == version.id,
        ))
        version.status = DocumentVersionStatus.QUEUED
        await session.flush()

    async def publish_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: UUID,
        document_id: UUID,
        version_id: UUID,
    ) -> Document:
        """Publish a ready version that belongs to an active document."""
        self._require_transaction(session)
        self._validate_uuid(tenant_id, "tenant_id")
        self._validate_uuid(document_id, "document_id")
        self._validate_uuid(version_id, "version_id")

        document = await session.scalar(
            select(Document)
            .where(Document.tenant_id == tenant_id, Document.id == document_id)
            .with_for_update()
        )
        if document is None:
            raise DocumentLifecycleNotFoundError("The tenant-owned document was not found.")
        if document.archived_at is not None:
            raise DocumentLifecycleError("Cannot publish a version for an archived document.")

        version = await session.scalar(
            select(DocumentVersion).where(
                DocumentVersion.tenant_id == tenant_id,
                DocumentVersion.document_id == document_id,
                DocumentVersion.id == version_id,
            )
        )
        if version is None:
            raise DocumentLifecycleNotFoundError("The version was not found for this tenant and document.")
        if version.status is not DocumentVersionStatus.READY:
            raise DocumentLifecycleError("Only READY versions can be published.")

        document.published_version_id = version.id
        await session.flush()
        return document

    @staticmethod
    def _has_source_details(version: DocumentVersion) -> bool:
        text_fields = (
            version.original_filename,
            version.media_type,
            version.source_object_key,
            version.content_sha256,
        )
        return all(isinstance(value, str) and value.strip() for value in text_fields) and bool(
            version.size_bytes and version.size_bytes > 0
        )

    @staticmethod
    def _require_transaction(session: AsyncSession) -> None:
        if not session.in_transaction():
            raise DocumentLifecycleError("Open a transaction before changing document lifecycle state.")

    @staticmethod
    def _validate_uuid(value: UUID, field_name: str) -> None:
        if not isinstance(value, UUID):
            raise TypeError(f"{field_name} must be a UUID.")

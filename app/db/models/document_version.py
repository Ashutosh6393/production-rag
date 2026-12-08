from uuid import UUID

from sqlalchemy import CheckConstraint, Enum, ForeignKeyConstraint, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.models.enums import DocumentVersionStatus


class DocumentVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "id", name="document_id_id"),
        UniqueConstraint("tenant_id", "document_id", "id", name="tenant_document_version_identity"),
        UniqueConstraint("document_id", "version_number", name="document_id_version_number"),
        UniqueConstraint("source_object_key"),
        CheckConstraint("version_number > 0", name="version_number_positive"),
        CheckConstraint("size_bytes IS NULL OR size_bytes > 0", name="size_bytes_positive"),
        CheckConstraint(
            "content_sha256 IS NULL OR content_sha256 ~ '^[0-9a-f]{64}$'",
            name="content_sha256_lower_hex",
        ),
        CheckConstraint(
            "source_object_key IS NULL OR length(trim(source_object_key)) > 0",
            name="source_object_key_nonblank",
        ),
        CheckConstraint(
            "original_filename IS NULL OR length(trim(original_filename)) > 0",
            name="original_filename_nonblank",
        ),
        CheckConstraint(
            "media_type IS NULL OR length(trim(media_type)) > 0",
            name="media_type_nonblank",
        ),
        CheckConstraint(
            "status NOT IN ('QUEUED', 'PROCESSING', 'INDEXING', 'READY') OR "
            "(source_object_key IS NOT NULL AND original_filename IS NOT NULL "
            "AND media_type IS NOT NULL AND content_sha256 IS NOT NULL AND size_bytes IS NOT NULL)",
            name="source_details_required_after_upload",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="document_version_tenant_document",
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    document_id: Mapped[UUID] = mapped_column(nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    search_write_id: Mapped[UUID | None] = mapped_column(nullable=True)
    status: Mapped[DocumentVersionStatus] = mapped_column(
        Enum(
            DocumentVersionStatus,
            name="document_version_status",
            values_callable=lambda statuses: [status.value for status in statuses],
        ),
        nullable=False,
        default=DocumentVersionStatus.UPLOADING,
        server_default=text("'UPLOADING'"),
    )
    original_filename: Mapped[str | None] = mapped_column(String(255))
    media_type: Mapped[str | None] = mapped_column(String(255))
    source_object_key: Mapped[str | None] = mapped_column(String(1024))
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(Integer)

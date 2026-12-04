from uuid import UUID

from sqlalchemy import JSON, CheckConstraint, ForeignKeyConstraint, Integer, String, Text, UniqueConstraint
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Chunk(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint(
            "document_version_id",
            "chunk_id",
            name="uq_document_chunks_document_version_chunk_id",
        ),
        UniqueConstraint(
            "document_version_id",
            "chunk_index",
            name="uq_document_chunks_document_version_chunk_index",
        ),
        CheckConstraint("chunk_index >= 0", name="chunk_index_nonnegative"),
        CheckConstraint("length(trim(chunk_id)) > 0", name="chunk_id_nonblank"),
        CheckConstraint("length(trim(text)) > 0", name="text_nonblank"),
        CheckConstraint("length(trim(source_name)) > 0", name="source_name_nonblank"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.document_id", "document_versions.id"],
            name="chunk_document_version",
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    document_id: Mapped[UUID] = mapped_column(nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(nullable=False)
    chunk_id: Mapped[str] = mapped_column(String(255), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source_name: Mapped[str] = mapped_column(String(1024), nullable=False)
    page_numbers: Mapped[list[int]] = mapped_column(JSON, nullable=False)
    metadata_payload: Mapped[dict[str, str | int | float | bool]] = mapped_column(
        "metadata",
        JSON,
        nullable=False,
        default=dict,
        server_default=sql_text("'{}'"),
    )

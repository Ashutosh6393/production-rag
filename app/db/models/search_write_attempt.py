from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class SearchWriteAttempt(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "search_write_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.document_id", "document_versions.id"],
            name="search_attempt_document_version",
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    document_id: Mapped[UUID] = mapped_column(nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(nullable=False)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("ingestion_jobs.id", ondelete="RESTRICT"), nullable=False)
    owner: Mapped[str] = mapped_column(String(255), nullable=False)
    next_cleanup_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

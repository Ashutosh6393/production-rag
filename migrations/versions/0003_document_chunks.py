"""Add version-scoped document chunks.

Revision ID: 0003_document_chunks
Revises: 0002_ingestion_jobs
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_document_chunks"
down_revision: str | Sequence[str] | None = "0002_ingestion_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_chunks",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_id", sa.String(length=255), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source_name", sa.String(length=1024), nullable=False),
        sa.Column("page_numbers", sa.JSON(), nullable=False),
        sa.Column("metadata", sa.JSON(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("chunk_index >= 0", name="chunk_index_nonnegative"),
        sa.CheckConstraint("length(trim(chunk_id)) > 0", name="chunk_id_nonblank"),
        sa.CheckConstraint("length(trim(text)) > 0", name="text_nonblank"),
        sa.CheckConstraint("length(trim(source_name)) > 0", name="source_name_nonblank"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.document_id", "document_versions.id"],
            name="chunk_document_version",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_chunks"),
        sa.UniqueConstraint(
            "document_version_id",
            "chunk_id",
            name="uq_document_chunks_document_version_chunk_id",
        ),
        sa.UniqueConstraint(
            "document_version_id",
            "chunk_index",
            name="uq_document_chunks_document_version_chunk_index",
        ),
    )


def downgrade() -> None:
    op.drop_table("document_chunks")

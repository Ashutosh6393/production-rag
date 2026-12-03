"""Create the initial document lifecycle schema.

Revision ID: 0001_document_lifecycle
Revises:
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_document_lifecycle"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

document_version_status = postgresql.ENUM(
    "UPLOADING",
    "QUEUED",
    "PROCESSING",
    "INDEXING",
    "READY",
    "FAILED",
    "CANCELLED",
    name="document_version_status",
)


def upgrade() -> None:
    bind = op.get_bind()
    document_version_status.create(bind, checkfirst=False)

    op.create_table(
        "tenants",
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("length(trim(name)) > 0", name="name_nonblank"),
        sa.CheckConstraint("length(trim(slug)) > 0", name="slug_nonblank"),
        sa.PrimaryKeyConstraint("id", name="pk_tenants"),
        sa.UniqueConstraint("slug", name="uq_tenants_slug"),
    )
    op.create_table(
        "documents",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("published_version_id", sa.Uuid(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("length(trim(title)) > 0", name="title_nonblank"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_documents_tenant_id_tenants", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id"),
    )
    op.create_table(
        "document_versions",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            postgresql.ENUM(
                "UPLOADING",
                "QUEUED",
                "PROCESSING",
                "INDEXING",
                "READY",
                "FAILED",
                "CANCELLED",
                name="document_version_status",
                create_type=False,
            ),
            server_default=sa.text("'UPLOADING'"),
            nullable=False,
        ),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column("media_type", sa.String(length=255), nullable=True),
        sa.Column("source_object_key", sa.String(length=1024), nullable=True),
        sa.Column("content_sha256", sa.String(length=64), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("version_number > 0", name="version_number_positive"),
        sa.CheckConstraint("size_bytes IS NULL OR size_bytes > 0", name="size_bytes_positive"),
        sa.CheckConstraint(
            "content_sha256 IS NULL OR content_sha256 ~ '^[0-9a-f]{64}$'",
            name="content_sha256_lower_hex",
        ),
        sa.CheckConstraint(
            "source_object_key IS NULL OR length(trim(source_object_key)) > 0",
            name="source_object_key_nonblank",
        ),
        sa.CheckConstraint(
            "original_filename IS NULL OR length(trim(original_filename)) > 0",
            name="original_filename_nonblank",
        ),
        sa.CheckConstraint(
            "media_type IS NULL OR length(trim(media_type)) > 0",
            name="media_type_nonblank",
        ),
        sa.CheckConstraint(
            "status NOT IN ('QUEUED', 'PROCESSING', 'INDEXING', 'READY') OR "
            "(source_object_key IS NOT NULL AND original_filename IS NOT NULL "
            "AND media_type IS NOT NULL AND content_sha256 IS NOT NULL AND size_bytes IS NOT NULL)",
            name="source_details_required_after_upload",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="document_version_tenant_document",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_versions"),
        sa.UniqueConstraint("document_id", "id", name="uq_document_versions_document_id_id"),
        sa.UniqueConstraint("document_id", "version_number", name="uq_document_versions_document_id_version_number"),
        sa.UniqueConstraint("source_object_key", name="uq_document_versions_source_object_key"),
    )
    op.create_foreign_key(
        "published_version_same_document",
        "documents",
        "document_versions",
        ["id", "published_version_id"],
        ["document_id", "id"],
    )


def downgrade() -> None:
    op.drop_constraint("published_version_same_document", "documents", type_="foreignkey")
    op.drop_table("document_versions")
    op.drop_table("documents")
    op.drop_table("tenants")
    document_version_status.drop(op.get_bind(), checkfirst=False)

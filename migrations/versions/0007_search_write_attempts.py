"""Track search writes that may need cleanup.

Revision ID: 0007_search_write_attempts
Revises: 0006_search_write_id
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_search_write_attempts"
down_revision: str | Sequence[str] | None = "0006_search_write_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "search_write_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("ingestion_jobs.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("owner", sa.String(255), nullable=False),
        sa.Column("next_cleanup_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.document_id", "document_versions.id"],
            name="search_attempt_document_version", ondelete="RESTRICT",
        ),
    )


def downgrade() -> None:
    op.drop_table("search_write_attempts")

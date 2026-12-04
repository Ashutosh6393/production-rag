"""Add durable ingestion jobs.

Revision ID: 0002_ingestion_jobs
Revises: 0001_document_lifecycle
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_ingestion_jobs"
down_revision: str | Sequence[str] | None = "0001_document_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ingestion_job_status = postgresql.ENUM(
    "PENDING",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    name="ingestion_job_status",
)


def upgrade() -> None:
    ingestion_job_status.create(op.get_bind(), checkfirst=False)
    op.create_unique_constraint(
        "uq_document_versions_tenant_document_version_identity",
        "document_versions",
        ["tenant_id", "document_id", "id"],
    )
    op.create_table(
        "ingestion_jobs",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            postgresql.ENUM(
                "PENDING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED",
                name="ingestion_job_status", create_type=False,
            ),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("3"), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.String(length=255), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=100), nullable=True),
        sa.Column("last_error_message", sa.String(length=1000), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts > 0 AND attempt_count <= max_attempts",
            name="attempt_bounds",
        ),
        sa.CheckConstraint("status <> 'PENDING' OR attempt_count < max_attempts", name="pending_attempt_available"),
        sa.CheckConstraint(
            "status NOT IN ('RUNNING', 'SUCCEEDED', 'FAILED') OR attempt_count > 0",
            name="attempt_required_after_start",
        ),
        sa.CheckConstraint(
            "(status IN ('PENDING', 'RUNNING') AND completed_at IS NULL) OR "
            "(status IN ('SUCCEEDED', 'FAILED', 'CANCELLED') AND completed_at IS NOT NULL)",
            name="completion_matches_status",
        ),
        sa.CheckConstraint(
            "(status = 'RUNNING' AND started_at IS NOT NULL AND lease_owner IS NOT NULL "
            "AND lease_expires_at IS NOT NULL) OR "
            "(status <> 'RUNNING' AND lease_owner IS NULL AND lease_expires_at IS NULL)",
            name="lease_matches_running_status",
        ),
        sa.CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="idempotency_key_nonblank",
        ),
        sa.CheckConstraint("lease_owner IS NULL OR length(trim(lease_owner)) > 0", name="lease_owner_nonblank"),
        sa.CheckConstraint("last_error_code IS NULL OR length(trim(last_error_code)) > 0", name="error_code_nonblank"),
        sa.CheckConstraint(
            "last_error_message IS NULL OR length(trim(last_error_message)) > 0",
            name="error_message_nonblank",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.document_id", "document_versions.id"],
            name="ingestion_job_document_version",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ingestion_jobs"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_ingestion_jobs_tenant_idempotency_key"),
    )


def downgrade() -> None:
    op.drop_table("ingestion_jobs")
    op.drop_constraint(
        "uq_document_versions_tenant_document_version_identity",
        "document_versions",
        type_="unique",
    )
    ingestion_job_status.drop(op.get_bind(), checkfirst=False)

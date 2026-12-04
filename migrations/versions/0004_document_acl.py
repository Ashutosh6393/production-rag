"""Add document access grants.

Revision ID: 0004_document_acl
Revises: 0003_document_chunks
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_document_acl"
down_revision: str | Sequence[str] | None = "0003_document_chunks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

document_acl_principal_type = postgresql.ENUM("USER", "GROUP", name="document_acl_principal_type")
document_permission = postgresql.ENUM("READ", "WRITE", "ADMIN", name="document_permission")


def upgrade() -> None:
    bind = op.get_bind()
    document_acl_principal_type.create(bind, checkfirst=False)
    document_permission.create(bind, checkfirst=False)
    op.create_table(
        "document_acls",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column(
            "principal_type",
            postgresql.ENUM("USER", "GROUP", name="document_acl_principal_type", create_type=False),
            nullable=False,
        ),
        sa.Column("principal_id", sa.Uuid(), nullable=False),
        sa.Column(
            "permission",
            postgresql.ENUM("READ", "WRITE", "ADMIN", name="document_permission", create_type=False),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="document_acl_tenant_document",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_acls"),
        sa.UniqueConstraint(
            "tenant_id",
            "document_id",
            "principal_type",
            "principal_id",
            "permission",
            name="uq_document_acls_subject_permission",
        ),
    )


def downgrade() -> None:
    op.drop_table("document_acls")
    document_permission.drop(op.get_bind(), checkfirst=False)
    document_acl_principal_type.drop(op.get_bind(), checkfirst=False)

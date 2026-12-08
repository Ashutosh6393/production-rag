"""Add user management records.

Revision ID: 0008_user_management
Revises: 0007_search_write_attempts
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_user_management"
down_revision: str | Sequence[str] | None = "0007_search_write_attempts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def timestamps():
    return [sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())]


def upgrade() -> None:
    op.create_table("users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(255)), sa.Column("email", sa.String(320)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        *timestamps(),
        sa.UniqueConstraint("issuer", "subject", name="issuer_subject"),
        sa.CheckConstraint("length(trim(issuer)) > 0", name="ck_users_issuer_nonblank"),
        sa.CheckConstraint("length(trim(subject)) > 0", name="ck_users_subject_nonblank"))
    op.create_table("workspace_memberships",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        *timestamps(),
        sa.UniqueConstraint("tenant_id", "user_id", name="tenant_user"),
        sa.CheckConstraint("role IN ('ADMIN', 'MEMBER')", name="ck_workspace_memberships_valid_role"))
    op.create_table("workspace_invitations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("email", sa.String(320), nullable=False), sa.Column("role", sa.String(16), nullable=False),
        sa.Column("secret_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True)), sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        *timestamps(),
        sa.CheckConstraint("role IN ('ADMIN', 'MEMBER')", name="ck_workspace_invitations_valid_role"),
        sa.CheckConstraint("length(trim(email)) > 0", name="ck_workspace_invitations_email_nonblank"),
        sa.CheckConstraint("secret_hash ~ '^[0-9a-f]{64}$'", name="ck_workspace_invitations_secret_hash_valid"),
        sa.CheckConstraint("accepted_at IS NULL OR revoked_at IS NULL", name="ck_workspace_invitations_single_close_reason"))
    op.create_index("uq_workspace_invitations_open_email", "workspace_invitations", ["tenant_id", "email"],
                    unique=True, postgresql_where=sa.text("accepted_at IS NULL AND revoked_at IS NULL"))
    op.create_table("access_audits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("action", sa.String(100), nullable=False), sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("target_id", sa.Uuid()), *timestamps(),
        sa.CheckConstraint("length(trim(action)) > 0", name="ck_access_audits_action_nonblank"),
        sa.CheckConstraint("outcome IN ('SUCCESS', 'DENIED')", name="ck_access_audits_valid_outcome"))


def downgrade() -> None:
    op.drop_table("access_audits")
    op.drop_table("workspace_invitations")
    op.drop_table("workspace_memberships")
    op.drop_table("users")

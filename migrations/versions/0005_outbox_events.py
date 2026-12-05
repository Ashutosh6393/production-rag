"""Add saved outgoing messages.

Revision ID: 0005_outbox_events
Revises: 0004_document_acl
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_outbox_events"
down_revision: str | Sequence[str] | None = "0004_document_acl"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("event_type", sa.String(255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("length(trim(event_type)) > 0", name="ck_outbox_events_event_type_nonblank"),
    )


def downgrade() -> None:
    op.drop_table("outbox_events")

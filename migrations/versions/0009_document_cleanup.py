"""Track completion of archived document data cleanup.

Revision ID: 0009_document_cleanup
Revises: 0008_user_management
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_document_cleanup"
down_revision: str | Sequence[str] | None = "0008_user_management"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("cleanup_completed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("documents", "cleanup_completed_at")

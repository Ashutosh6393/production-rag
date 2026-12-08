"""Save the search-write ID selected by the successful attempt.

Revision ID: 0006_search_write_id
Revises: 0005_outbox_events
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_search_write_id"
down_revision: str | Sequence[str] | None = "0005_outbox_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("document_versions", sa.Column("search_write_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("document_versions", "search_write_id")

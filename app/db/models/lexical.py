from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ChunkLexical(Base):
    __tablename__ = "chunk_lexical"
    __table_args__ = (CheckConstraint("token_count >= 0", name="token_count_nonnegative"),)

    chunk_row_id: Mapped[UUID] = mapped_column(ForeignKey("document_chunks.id", ondelete="CASCADE"), primary_key=True)
    token_count: Mapped[int]


class ChunkTerm(Base):
    __tablename__ = "chunk_terms"
    __table_args__ = (
        CheckConstraint("frequency > 0", name="frequency_positive"),
        Index("ix_chunk_terms_tenant_term", "tenant_id", "term"),
    )

    chunk_row_id: Mapped[UUID] = mapped_column(ForeignKey("chunk_lexical.chunk_row_id", ondelete="CASCADE"),
                                              primary_key=True)
    term: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant_id: Mapped[UUID]
    frequency: Mapped[int]

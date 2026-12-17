from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chunk, ChunkLexical, ChunkTerm
from app.retrieval.fusion import RankedPassage

LexicalRanker = Literal["bm25", "tfidf", "keyword"]


async def search_lexical(
    session: AsyncSession, readable: Select, tenant_id: UUID, version_ids: Sequence[UUID], *,
    query: str, ranker: LexicalRanker = "bm25", limit: int = 30,
) -> list[RankedPassage]:
    """Rank words using only the currently readable, published passages."""
    if not version_ids:
        return []
    allowed = readable.subquery()
    searchable = (
        select(Chunk.id, Chunk.document_id, Chunk.chunk_id, ChunkLexical.token_count)
        .join(allowed, and_(Chunk.document_id == allowed.c.id,
                            Chunk.document_version_id == allowed.c.published_version_id))
        .outerjoin(ChunkLexical, ChunkLexical.chunk_row_id == Chunk.id)
        .where(Chunk.tenant_id == tenant_id, Chunk.document_version_id.in_(version_ids))
        .cte("searchable_passages")
    )
    # The same SQL snapshot governs both matches and the collection statistics.
    stats = select(
        func.count().label("total"),
        func.count(searchable.c.token_count).label("indexed"),
        func.avg(searchable.c.token_count).label("average_length"),
    ).select_from(searchable).cte("passage_stats")
    query_terms = select(func.workspace_search_tokens(query).label("term")).distinct().cte("query_terms")
    matches = (
        select(searchable.c.document_id, searchable.c.chunk_id, searchable.c.token_count, ChunkTerm.frequency,
               func.count().over(partition_by=ChunkTerm.term).label("document_frequency"),
               stats.c.total, stats.c.average_length)
        .select_from(ChunkTerm)
        .join(query_terms, query_terms.c.term == ChunkTerm.term)
        .join(searchable, searchable.c.id == ChunkTerm.chunk_row_id)
        .join(stats, stats.c.total == stats.c.indexed)
        .where(ChunkTerm.tenant_id == tenant_id)
        .subquery()
    )
    m = matches.c
    if ranker == "keyword":
        score = func.count()
    elif ranker == "tfidf":
        # Log-scaled term frequency with smoothed inverse document frequency.
        score = func.sum((1 + func.ln(m.frequency)) * (1 + func.ln((m.total + 1.0) / (m.document_frequency + 1.0))))
    else:
        rarity = func.ln(1 + (m.total - m.document_frequency + 0.5) / (m.document_frequency + 0.5))
        length_ratio = m.token_count / func.nullif(m.average_length, 0)
        score = func.sum(rarity * m.frequency * 2.2 / (m.frequency + 1.2 * (0.25 + 0.75 * length_ratio)))
    score = score.label("relevance")
    statement = (select(m.document_id, m.chunk_id, score).group_by(m.document_id, m.chunk_id)
                 .order_by(score.desc(), m.document_id, m.chunk_id).limit(limit))
    rows = await session.execute(statement)
    return [RankedPassage(str(document_id), chunk_id, float(relevance)) for document_id, chunk_id, relevance in rows]

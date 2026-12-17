"""Add keyword index rows for documents saved before the index was installed."""
import argparse
import asyncio
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.session import Database

_BACKFILL = text("""
    WITH pending AS MATERIALIZED (
        SELECT chunk.id, chunk.tenant_id, chunk.text
        FROM document_chunks AS chunk
        JOIN documents AS document ON document.id = chunk.document_id AND document.tenant_id = chunk.tenant_id
        LEFT JOIN chunk_lexical AS indexed ON indexed.chunk_row_id = chunk.id
        WHERE indexed.chunk_row_id IS NULL AND document.archived_at IS NULL
          AND (CAST(:tenant_id AS uuid) IS NULL OR chunk.tenant_id = CAST(:tenant_id AS uuid))
        ORDER BY chunk.id
        LIMIT :batch_size
        FOR UPDATE OF document, chunk
    )
    SELECT index_workspace_chunk(id, tenant_id, text) FROM pending
""")


async def backfill_batch(session: AsyncSession, batch_size: int, *, tenant_id: UUID | None = None) -> int:
    """Index one batch. The caller commits before taking another batch."""
    rows = await session.execute(_BACKFILL, {"batch_size": batch_size, "tenant_id": tenant_id})
    return len(rows.all())


async def run(batch_size: int) -> None:
    database = Database(get_settings())
    count = 0
    try:
        while True:
            async with database.session_factory.begin() as session:
                updated = await backfill_batch(session, batch_size)
            if not updated:
                break
            count += updated
            print(f"Indexed {count} passages.", flush=True)
    finally:
        await database.dispose()
    print(f"Keyword backfill complete. Indexed {count} passages.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=250)
    options = parser.parse_args()
    if not 1 <= options.batch_size <= 1000:
        parser.error("--batch-size must be between 1 and 1000")
    asyncio.run(run(options.batch_size))

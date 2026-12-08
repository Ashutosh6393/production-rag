import asyncio
from datetime import timedelta

from sqlalchemy import func, or_, select

from app.db.models import DocumentVersion, IngestionJob, IngestionJobStatus, SearchWriteAttempt


async def cleanup_one(session_factory, store) -> bool:
    """Clean one tracked attempt that cannot publish, keeping its record for later checks."""
    async with session_factory.begin() as session:
        row = (await session.execute(
            select(SearchWriteAttempt)
            .join(IngestionJob, IngestionJob.id == SearchWriteAttempt.job_id)
            .join(DocumentVersion, DocumentVersion.id == SearchWriteAttempt.document_version_id)
            .where(
                SearchWriteAttempt.next_cleanup_at <= func.clock_timestamp(),
                IngestionJob.tenant_id == SearchWriteAttempt.tenant_id,
                IngestionJob.document_id == SearchWriteAttempt.document_id,
                IngestionJob.document_version_id == SearchWriteAttempt.document_version_id,
                DocumentVersion.tenant_id == SearchWriteAttempt.tenant_id,
                DocumentVersion.document_id == SearchWriteAttempt.document_id,
                DocumentVersion.search_write_id.is_distinct_from(SearchWriteAttempt.id),
                or_(IngestionJob.status != IngestionJobStatus.RUNNING,
                    IngestionJob.lease_owner.is_distinct_from(SearchWriteAttempt.owner)),
            )
            .order_by(SearchWriteAttempt.next_cleanup_at, SearchWriteAttempt.id)
            .limit(1)
            .with_for_update(of=(IngestionJob, SearchWriteAttempt), skip_locked=True)
        )).scalar_one_or_none()
        if row is None:
            return False
        await asyncio.to_thread(store.delete_attempt, tenant_id=str(row.tenant_id),
                                document_id=str(row.document_id), version_id=str(row.id))
        row.next_cleanup_at = func.clock_timestamp() + timedelta(hours=1)
        await session.flush()
        return True


async def cleanup_pending(session_factory, store, limit: int = 20) -> int:
    """Clean a bounded number of old attempts in separate transactions."""
    count = 0
    while count < limit and await cleanup_one(session_factory, store):
        count += 1
    return count

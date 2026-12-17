import asyncio
import re
from pathlib import Path

from sqlalchemy import delete, func, select, text

from app.db.models import Chunk, ChunkLexical, Document, DocumentVersion, IngestionJob, IngestionJobStatus
from app.storage.s3 import S3Storage

_GENERATED_KEY = re.compile(r"[0-9a-f]{32}\.(?:pdf|txt|html|docx)\Z")


async def cleanup_one(session_factory, store, upload_directory: Path, s3_storage: S3Storage | None = None) -> bool:
    """Remove data for one archived document, then record completion for safe retries."""
    active_job = select(IngestionJob.id).where(
        IngestionJob.tenant_id == Document.tenant_id,
        IngestionJob.document_id == Document.id,
        IngestionJob.status == IngestionJobStatus.RUNNING,
    ).exists()
    async with session_factory.begin() as session:
        document = await session.scalar(
            select(Document)
            .where(
                # The one-hour claim lease lets an abandoned search write finish first.
                Document.archived_at <= func.clock_timestamp() - text("INTERVAL '1 hour'"),
                Document.cleanup_completed_at.is_(None),
                ~active_job,
            )
            .order_by(Document.archived_at, Document.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if document is None:
            return False
        versions = list(await session.scalars(
            select(DocumentVersion).where(
                DocumentVersion.tenant_id == document.tenant_id,
                DocumentVersion.document_id == document.id,
            )
        ))

        await asyncio.to_thread(store.delete_document, tenant_id=str(document.tenant_id),
                                document_id=str(document.id))
        root = upload_directory.resolve()
        for version in versions:
            reference = version.source_object_key
            if not reference:
                continue
            if reference.startswith("s3://"):
                if s3_storage is None:
                    raise RuntimeError("S3 storage is required to clean this document.")
                key = s3_storage.key_from_reference(reference)
                await asyncio.to_thread(s3_storage.delete, key)
                continue
            if not _GENERATED_KEY.fullmatch(reference):
                raise ValueError("Invalid local document storage key.")
            source = (root / reference).resolve()
            if source.parent != root:
                raise ValueError("Invalid local document storage path.")
            await asyncio.to_thread(source.unlink, missing_ok=True)

        chunk_ids = select(Chunk.id).where(Chunk.tenant_id == document.tenant_id, Chunk.document_id == document.id)
        await session.execute(delete(ChunkLexical).where(ChunkLexical.chunk_row_id.in_(chunk_ids)))
        document.cleanup_completed_at = func.clock_timestamp()
        await session.flush()
        return True


async def cleanup_pending(session_factory, store, upload_directory: Path, s3_storage=None, limit: int = 20) -> int:
    """Clean a bounded number of archived documents in separate transactions."""
    count = 0
    while count < limit and await cleanup_one(session_factory, store, upload_directory, s3_storage):
        count += 1
    return count

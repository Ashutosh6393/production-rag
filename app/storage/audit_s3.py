import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import DocumentVersion
from app.db.session import Database
from app.storage.s3 import S3Storage, create_s3_storage


async def find_candidates(storage: S3Storage, session: AsyncSession, *, cutoff: datetime) -> list[str]:
    """List old objects without a visible version reference; never delete them."""
    keys = await asyncio.to_thread(storage.list_before, cutoff)
    referenced = set()
    for start in range(0, max(len(keys), 1), 500):
        references = [storage.reference(key) for key in keys[start:start + 500]]
        result = await session.scalars(
            select(DocumentVersion.source_object_key).where(DocumentVersion.source_object_key.in_(references))
        )
        referenced.update(result)
    return [key for key in keys if storage.reference(key) not in referenced]


async def audit() -> list[str]:
    settings = get_settings()
    storage = create_s3_storage(settings)
    if storage is None:
        raise ValueError("S3_BUCKET is required to check private storage.")
    try:
        database = Database(settings)
        try:
            async with database.session_factory.begin() as session:
                return await find_candidates(storage, session, cutoff=datetime.now(UTC) - timedelta(days=1))
        finally:
            await database.dispose()
    finally:
        storage.close()


def main() -> None:
    candidates = asyncio.run(audit())
    print("Possible unused private files; review each one. A running upload may not be visible yet.")
    for key in candidates:
        print(key)
    print(f"Found {len(candidates)} possible unused file(s). Nothing was deleted.")


if __name__ == "__main__":
    main()

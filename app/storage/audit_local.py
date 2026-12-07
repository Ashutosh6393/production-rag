import asyncio
import re
import stat
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import DocumentVersion
from app.db.session import Database


async def find_candidates(directory: Path, session: AsyncSession, *, cutoff: float) -> list[str]:
    """List old local documents without a visible version reference; never delete them."""
    names = []
    for path in directory.iterdir():
        if re.fullmatch(r"[0-9a-f]{32}\.(?:pdf|txt|html|docx)", path.name) is None:
            continue
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
            names.append(path.name)

    names.sort()
    referenced = set()
    for start in range(0, max(len(names), 1), 500):
        batch = names[start:start + 500]
        result = await session.scalars(
            select(DocumentVersion.source_object_key).where(DocumentVersion.source_object_key.in_(batch))
        )
        referenced.update(result)
    return [name for name in names if name not in referenced]


async def audit() -> list[str]:
    settings = get_settings()
    database = Database(settings)
    try:
        async with database.session_factory.begin() as session:
            return await find_candidates(settings.local_upload_directory, session, cutoff=time.time() - 86400)
    finally:
        await database.dispose()


def main() -> None:
    candidates = asyncio.run(audit())
    print("Possible unused local files; review each one. A running upload may not be visible yet.")
    for name in candidates:
        print(name)
    print(f"Found {len(candidates)} possible unused file(s). Nothing was deleted.")


if __name__ == "__main__":
    main()

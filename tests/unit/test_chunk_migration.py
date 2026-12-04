from io import StringIO

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

import app.db.models  # noqa: F401
from app.db.base import Base


def _chunk_migration():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    revision = script.get_revision("0003_document_chunks")
    assert revision is not None
    return revision.module


def _run_migration_step(step: str) -> str:
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={
            "as_sql": True,
            "literal_binds": True,
            "output_buffer": output,
            "target_metadata": Base.metadata,
        },
    )
    with Operations.context(context):
        getattr(_chunk_migration(), step)()
    return output.getvalue().lower()


def test_chunk_migration_creates_version_scoped_table() -> None:
    sql = _run_migration_step("upgrade")

    assert "create table document_chunks" in sql
    assert "chunk_document_version" in sql
    assert "references document_versions (tenant_id, document_id, id)" in sql
    assert "uq_document_chunks_document_version_chunk_id" in sql
    assert "uq_document_chunks_document_version_chunk_index" in sql
    assert "ck_document_chunks_chunk_index_nonnegative" in sql


def test_chunk_migration_downgrade_drops_table() -> None:
    sql = _run_migration_step("downgrade")

    assert "drop table document_chunks" in sql

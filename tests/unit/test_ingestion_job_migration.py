from io import StringIO

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

import app.db.models  # noqa: F401
from app.db.base import Base


def _job_migration():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    revision = script.get_revision("0002_ingestion_jobs")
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
        getattr(_job_migration(), step)()
    return output.getvalue().lower()


def test_ingestion_job_migration_adds_composite_key_and_job_table() -> None:
    sql = _run_migration_step("upgrade")

    assert "create type ingestion_job_status" in sql
    assert "uq_document_versions_tenant_document_version_identity" in sql
    assert "create table ingestion_jobs" in sql
    assert "document_version_id" in sql
    assert "references document_versions (tenant_id, document_id, id)" in sql
    assert "uq_ingestion_jobs_tenant_idempotency_key" in sql


def test_ingestion_job_migration_removes_job_before_composite_key_and_enum() -> None:
    sql = _run_migration_step("downgrade")

    assert sql.index("drop table ingestion_jobs") < sql.index(
        "drop constraint uq_document_versions_tenant_document_version_identity"
    )
    assert sql.index("drop constraint uq_document_versions_tenant_document_version_identity") < sql.index(
        "drop type ingestion_job_status"
    )

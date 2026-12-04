from io import StringIO

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

import app.db.models  # noqa: F401
from app.db.base import Base


def _migration_module():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    revision = script.get_revision("0001_document_lifecycle")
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
        getattr(_migration_module(), step)()
    return output.getvalue()


def test_initial_migration_upgrade_creates_document_lifecycle_schema() -> None:
    sql = _run_migration_step("upgrade").lower()

    assert "create table tenants" in sql
    assert "create table documents" in sql
    assert "create table document_versions" in sql
    assert "create type document_version_status" in sql
    assert "published_version_same_document" in sql


def test_initial_migration_creates_enum_once_and_uses_model_constraint_names() -> None:
    sql = _run_migration_step("upgrade").lower()

    assert sql.count("create type document_version_status") == 1
    assert "ck_tenants_name_nonblank" in sql
    assert "ck_documents_title_nonblank" in sql
    assert "ck_document_versions_version_number_positive" in sql
    assert "ck_tenants_ck_tenants_name_nonblank" not in sql


def test_initial_migration_downgrade_removes_schema_in_safe_order() -> None:
    sql = _run_migration_step("downgrade").lower()

    assert "drop constraint published_version_same_document" in sql
    assert "drop constraint fk_documents_published_version_same_document" not in sql
    assert sql.index("drop table document_versions") < sql.index("drop table documents")
    assert sql.index("drop table documents") < sql.index("drop table tenants")
    assert "drop type document_version_status" in sql

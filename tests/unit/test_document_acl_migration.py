from io import StringIO

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

import app.db.models  # noqa: F401
from app.db.base import Base


def _acl_migration():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    revision = script.get_revision("0004_document_acl")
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
        getattr(_acl_migration(), step)()
    return output.getvalue().lower()


def test_document_acl_migration_creates_permission_grants() -> None:
    sql = _run_migration_step("upgrade")

    assert "create type document_acl_principal_type" in sql
    assert "create type document_permission" in sql
    assert "create table document_acls" in sql
    assert "references documents (tenant_id, id)" in sql
    assert "uq_document_acls_subject_permission" in sql


def test_document_acl_migration_drops_table_before_enum_types() -> None:
    sql = _run_migration_step("downgrade")

    assert sql.index("drop table document_acls") < sql.index("drop type document_permission")
    assert sql.index("drop type document_permission") < sql.index("drop type document_acl_principal_type")

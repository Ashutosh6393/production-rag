from io import StringIO

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, ForeignKeyConstraint

from app.db.base import Base
from app.db.models import OutboxEvent


def test_outbox_event_has_message_and_delivery_fields():
    table = OutboxEvent.__table__
    assert Base.metadata.tables["outbox_events"] is table
    assert {"id", "tenant_id", "event_type", "payload", "created_at", "published_at"} <= set(table.c.keys())
    assert not table.c.payload.nullable
    assert table.c.published_at.nullable


def test_outbox_event_is_tenant_linked_and_rejects_blank_type():
    table = OutboxEvent.__table__
    assert any(
        isinstance(c, ForeignKeyConstraint)
        and tuple(e.target_fullname for e in c.elements) == ("tenants.id",)
        for c in table.constraints
    )
    assert any(isinstance(c, CheckConstraint) and "trim(event_type)" in str(c.sqltext) for c in table.constraints)


def test_outbox_migration_creates_and_drops_table():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("0005_outbox_events")
    assert revision is not None
    assert revision.down_revision == "0004_document_acl"
    for step, expected in (("upgrade", "create table outbox_events"), ("downgrade", "drop table outbox_events")):
        output = StringIO()
        context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
        with Operations.context(context):
            getattr(revision.module, step)()
        sql = output.getvalue().lower()
        assert expected in sql
        if step == "upgrade":
            assert "references tenants (id)" in sql
            assert "trim(event_type)" in sql

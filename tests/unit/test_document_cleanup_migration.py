from io import StringIO

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from app.db.models import Document


def test_document_cleanup_marker_has_upgrade_and_downgrade():
    table = Document.__table__
    assert "cleanup_completed_at" in table.c
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("0009_document_cleanup")
    assert revision is not None and revision.down_revision == "0008_user_management"

    for step, expected in (("upgrade", "add column cleanup_completed_at"),
                           ("downgrade", "drop column cleanup_completed_at")):
        output = StringIO()
        context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
        with Operations.context(context):
            getattr(revision.module, step)()
        assert expected in output.getvalue().lower()

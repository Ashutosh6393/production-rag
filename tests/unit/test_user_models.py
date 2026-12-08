from sqlalchemy import CheckConstraint, UniqueConstraint

from app.db.base import Base


def test_account_tables_are_registered_and_scoped():
    from app.db.models import AccessAudit, User, WorkspaceInvitation, WorkspaceMembership

    assert {"users", "workspace_memberships", "workspace_invitations", "access_audits"} <= set(Base.metadata.tables)
    assert ("issuer", "subject") in {tuple(c.name for c in item.columns) for item in User.__table__.constraints
                                     if isinstance(item, UniqueConstraint)}
    assert ("tenant_id", "user_id") in {tuple(c.name for c in item.columns)
                                        for item in WorkspaceMembership.__table__.constraints
                                        if isinstance(item, UniqueConstraint)}
    for model in (WorkspaceMembership, WorkspaceInvitation):
        assert any("role" in str(item.sqltext) for item in model.__table__.constraints if isinstance(item, CheckConstraint))
    assert {"tenant_id", "actor_id", "action", "outcome", "target_id"} <= set(AccessAudit.__table__.columns.keys())
    assert any(index.unique and index.dialect_options["postgresql"]["where"] is not None
               for index in WorkspaceInvitation.__table__.indexes)

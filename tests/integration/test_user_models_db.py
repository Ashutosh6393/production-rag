import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def test_account_constraints_and_rollback():
    from app.db.models import AccessAudit, Tenant, User, WorkspaceInvitation, WorkspaceMembership

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Account test", slug=uuid4().hex)
                user = User(issuer="https://issuer.example/", subject=uuid4().hex)
                other = User(issuer="https://issuer.example/", subject=uuid4().hex)
                session.add_all([tenant, user, other])
                await session.flush()
                session.add(WorkspaceMembership(tenant_id=tenant.id, user_id=user.id, role="ADMIN"))
                await session.flush()
                for row in (
                    User(issuer=user.issuer, subject=user.subject),
                    WorkspaceMembership(tenant_id=tenant.id, user_id=user.id, role="MEMBER"),
                    WorkspaceMembership(tenant_id=tenant.id, user_id=uuid4(), role="MEMBER"),
                    WorkspaceMembership(tenant_id=uuid4(), user_id=user.id, role="MEMBER"),
                    WorkspaceMembership(tenant_id=tenant.id, user_id=other.id, role="OWNER"),
                ):
                    with pytest.raises(IntegrityError):
                        async with session.begin_nested():
                            session.add(row)
                            await session.flush()
                invite = WorkspaceInvitation(tenant_id=tenant.id, email="a@example.com", role="MEMBER",
                    secret_hash="a" * 64, expires_at=datetime.now(UTC) + timedelta(days=1), created_by=user.id)
                session.add(invite)
                await session.flush()
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        session.add(WorkspaceInvitation(tenant_id=tenant.id, email="a@example.com", role="MEMBER",
                            secret_hash="b" * 64, expires_at=datetime.now(UTC) + timedelta(days=1), created_by=user.id))
                        await session.flush()
                tenant_id = tenant.id
                async with session.begin_nested() as savepoint:
                    session.add(AccessAudit(tenant_id=tenant.id, actor_id=user.id, action="member.add",
                                            outcome="SUCCESS", target_id=user.id))
                    await session.flush()
                    await savepoint.rollback()
                assert await session.scalar(select(func.count()).select_from(AccessAudit).where(
                    AccessAudit.tenant_id == tenant_id)) == 0
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())

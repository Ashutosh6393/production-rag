import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import (
    AccessAudit,
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    Tenant,
    User,
    WorkspaceMembership,
)


def test_membership_changes_preserve_workspace_and_document_admins():
    from app.api.memberships import MembershipError, change_membership

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Workspace", slug=uuid4().hex)
                admin = User(issuer="https://test/", subject=uuid4().hex)
                member = User(issuer="https://test/", subject=uuid4().hex)
                session.add_all([tenant, admin, member])
                await session.flush()
                document = Document(tenant_id=tenant.id, title="Private")
                session.add_all([document, WorkspaceMembership(tenant_id=tenant.id, user_id=admin.id, role="ADMIN"),
                                 WorkspaceMembership(tenant_id=tenant.id, user_id=member.id, role="MEMBER")])
                await session.flush()
                session.add(DocumentACL(tenant_id=tenant.id, document_id=document.id,
                    principal_type=DocumentACLPrincipalType.USER, principal_id=admin.id, permission=DocumentPermission.ADMIN))
                await session.flush()
                with pytest.raises(MembershipError):
                    await change_membership(session, tenant_id=tenant.id, actor_id=member.id, target_id=admin.id,
                                            role="MEMBER", is_active=True)
                with pytest.raises(MembershipError):
                    await change_membership(session, tenant_id=tenant.id, actor_id=admin.id, target_id=admin.id,
                                            role="MEMBER", is_active=True)
                await change_membership(session, tenant_id=tenant.id, actor_id=admin.id, target_id=member.id,
                                        role="ADMIN", is_active=True)
                with pytest.raises(MembershipError):
                    await change_membership(session, tenant_id=tenant.id, actor_id=admin.id, target_id=admin.id,
                                            role="MEMBER", is_active=True)
                with pytest.raises(MembershipError):
                    await change_membership(session, tenant_id=tenant.id, actor_id=member.id, target_id=admin.id,
                                            role="ADMIN", is_active=False)
                session.add(DocumentACL(tenant_id=tenant.id, document_id=document.id,
                    principal_type=DocumentACLPrincipalType.USER, principal_id=member.id, permission=DocumentPermission.ADMIN))
                await session.flush()
                await change_membership(session, tenant_id=tenant.id, actor_id=member.id, target_id=admin.id,
                                        role="ADMIN", is_active=False)
                assert await session.scalar(select(func.count()).select_from(DocumentACL).where(
                    DocumentACL.tenant_id == tenant.id, DocumentACL.principal_id == admin.id)) == 0
                assert await session.scalar(select(func.count()).select_from(AccessAudit).where(
                    AccessAudit.tenant_id == tenant.id)) == 2
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_concurrent_admin_removal_keeps_one_admin():
    from app.api.memberships import MembershipError, change_membership

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tenant_id = None
        user_ids = []
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Race", slug=uuid4().hex)
                users = [User(issuer="https://test/", subject=uuid4().hex) for _ in range(2)]
                session.add_all([tenant, *users])
                await session.flush()
                tenant_id, user_ids = tenant.id, [user.id for user in users]
                session.add_all([WorkspaceMembership(tenant_id=tenant_id, user_id=user_id, role="ADMIN")
                                 for user_id in user_ids])
            async def remove(actor_id, target_id):
                try:
                    async with factory.begin() as session:
                        await change_membership(session, tenant_id=tenant_id, actor_id=actor_id,
                                                target_id=target_id, role="ADMIN", is_active=False)
                    return True
                except MembershipError:
                    return False
            assert sorted(await asyncio.gather(remove(user_ids[0], user_ids[1]), remove(user_ids[1], user_ids[0]))) == [False, True]
            async with factory() as session:
                assert await session.scalar(select(func.count()).select_from(WorkspaceMembership).where(
                    WorkspaceMembership.tenant_id == tenant_id, WorkspaceMembership.role == "ADMIN",
                    WorkspaceMembership.is_active.is_(True))) == 1
        finally:
            if tenant_id is not None:
                async with factory.begin() as session:
                    await session.execute(delete(AccessAudit).where(AccessAudit.tenant_id == tenant_id))
                    await session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.tenant_id == tenant_id))
                    await session.execute(delete(User).where(User.id.in_(user_ids)))
                    await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
            await engine.dispose()

    asyncio.run(check())

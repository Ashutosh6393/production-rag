import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import func, select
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


def test_document_sharing_checks_membership_and_keeps_an_admin():
    from app.api.sharing import SharingError, set_document_access

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant, other_tenant = Tenant(name="A", slug=uuid4().hex), Tenant(name="B", slug=uuid4().hex)
                admin = User(issuer="https://test/", subject=uuid4().hex)
                member = User(issuer="https://test/", subject=uuid4().hex)
                outsider = User(issuer="https://test/", subject=uuid4().hex)
                session.add_all([tenant, other_tenant, admin, member, outsider])
                await session.flush()
                doc = Document(tenant_id=tenant.id, title="private")
                session.add_all([doc, WorkspaceMembership(tenant_id=tenant.id, user_id=admin.id, role="ADMIN"),
                                 WorkspaceMembership(tenant_id=tenant.id, user_id=member.id, role="MEMBER"),
                                 WorkspaceMembership(tenant_id=other_tenant.id, user_id=outsider.id, role="ADMIN")])
                await session.flush()
                session.add(DocumentACL(tenant_id=tenant.id, document_id=doc.id, principal_type=DocumentACLPrincipalType.USER,
                                        principal_id=admin.id, permission=DocumentPermission.ADMIN))
                await session.flush()
                with pytest.raises(SharingError):
                    await set_document_access(session, tenant_id=tenant.id, document_id=doc.id, actor_id=member.id,
                                              target_id=member.id, permission=DocumentPermission.READ)
                with pytest.raises(SharingError):
                    await set_document_access(session, tenant_id=tenant.id, document_id=doc.id, actor_id=admin.id,
                                              target_id=outsider.id, permission=DocumentPermission.READ)
                with pytest.raises(SharingError):
                    await set_document_access(session, tenant_id=tenant.id, document_id=doc.id, actor_id=admin.id,
                                              target_id=admin.id, permission=None)
                for permission in (DocumentPermission.WRITE, DocumentPermission.ADMIN):
                    with pytest.raises(SharingError):
                        await set_document_access(session, tenant_id=tenant.id, document_id=doc.id, actor_id=admin.id,
                                                  target_id=member.id, permission=permission)
                await set_document_access(session, tenant_id=tenant.id, document_id=doc.id, actor_id=admin.id,
                                          target_id=member.id, permission=DocumentPermission.READ)
                grants = list(await session.scalars(select(DocumentACL).where(DocumentACL.document_id == doc.id,
                                                                             DocumentACL.principal_id == member.id)))
                assert len(grants) == 1 and grants[0].permission is DocumentPermission.READ
                # Existing owner grants must still receive last-owner protection.
                grants[0].permission = DocumentPermission.ADMIN
                await session.flush()
                await set_document_access(session, tenant_id=tenant.id, document_id=doc.id, actor_id=admin.id,
                                          target_id=admin.id, permission=None)
                with pytest.raises(SharingError):
                    await set_document_access(session, tenant_id=tenant.id, document_id=doc.id, actor_id=admin.id,
                                              target_id=member.id, permission=None)
                assert await session.scalar(select(func.count()).select_from(AccessAudit).where(
                    AccessAudit.tenant_id == tenant.id)) == 2
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())

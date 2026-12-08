import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import (
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    Tenant,
    User,
    WorkspaceMembership,
)


def test_workspace_and_document_access_use_current_membership():
    from app.api.access import active_membership, readable_documents

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                a, b = Tenant(name="A", slug=uuid4().hex), Tenant(name="B", slug=uuid4().hex)
                user, other = User(issuer="https://test/", subject=uuid4().hex), User(issuer="https://test/", subject=uuid4().hex)
                session.add_all([a, b, user, other])
                await session.flush()
                member = WorkspaceMembership(tenant_id=a.id, user_id=user.id, role="MEMBER")
                other_member = WorkspaceMembership(tenant_id=a.id, user_id=other.id, role="MEMBER")
                doc = Document(tenant_id=a.id, title="A")
                foreign = Document(tenant_id=b.id, title="B")
                session.add_all([member, other_member, doc, foreign])
                await session.flush()
                grant = DocumentACL(tenant_id=a.id, document_id=doc.id, principal_type=DocumentACLPrincipalType.USER,
                                    principal_id=user.id, permission=DocumentPermission.WRITE)
                session.add_all([grant, DocumentACL(tenant_id=b.id, document_id=foreign.id,
                    principal_type=DocumentACLPrincipalType.USER, principal_id=user.id, permission=DocumentPermission.READ)])
                await session.flush()

                async def visible(tenant_id, user_id):
                    return list(await session.scalars(readable_documents(tenant_id=tenant_id, user_id=user_id)))

                assert await active_membership(session, tenant_id=a.id, user_id=user.id) is not None
                assert await active_membership(session, tenant_id=b.id, user_id=user.id) is None
                assert await visible(a.id, user.id) == [doc]
                assert await visible(b.id, user.id) == []
                assert await visible(a.id, other.id) == []
                for permission in (DocumentPermission.READ, DocumentPermission.ADMIN):
                    grant.permission = permission
                    await session.flush()
                    assert await visible(a.id, user.id) == [doc]
                for item, field in ((member, "is_active"), (user, "is_active"), (a, "is_active")):
                    setattr(item, field, False)
                    await session.flush()
                    assert await active_membership(session, tenant_id=a.id, user_id=user.id) is None
                    assert await visible(a.id, user.id) == []
                    setattr(item, field, True)
                    await session.flush()
                from datetime import UTC, datetime

                doc.archived_at = datetime.now(UTC)
                await session.flush()
                assert await visible(a.id, user.id) == []
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())

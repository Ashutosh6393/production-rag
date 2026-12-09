import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import func, select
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


def test_bootstrap_dry_run_transfer_and_repeat_are_safe():
    from app.api.bootstrap import BootstrapError, bootstrap_workspace

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                slug, local_id, subject = uuid4().hex, uuid4(), uuid4().hex
                tenant = Tenant(name="Local", slug=slug)
                other = Tenant(name="Other", slug=uuid4().hex)
                session.add_all([tenant, other])
                await session.flush()
                doc = Document(tenant_id=tenant.id, title="Saved")
                foreign_doc = Document(tenant_id=other.id, title="Other")
                session.add_all([doc, foreign_doc])
                await session.flush()
                group_id = uuid4()
                session.add_all([
                    DocumentACL(tenant_id=tenant.id, document_id=doc.id, principal_type=DocumentACLPrincipalType.USER,
                                principal_id=local_id, permission=DocumentPermission.ADMIN),
                    DocumentACL(tenant_id=tenant.id, document_id=doc.id, principal_type=DocumentACLPrincipalType.GROUP,
                                principal_id=group_id, permission=DocumentPermission.READ),
                    DocumentACL(tenant_id=other.id, document_id=foreign_doc.id, principal_type=DocumentACLPrincipalType.USER,
                                principal_id=local_id, permission=DocumentPermission.ADMIN),
                ])
                await session.flush()
                args = {"issuer": "https://test/", "configured_issuer": "https://test/", "subject": subject,
                            "workspace_slug": slug, "workspace_name": "Local", "local_principal_id": local_id}
                plan = await bootstrap_workspace(session, **args, apply=False)
                assert plan.grants_to_transfer == 1
                assert await session.scalar(select(func.count()).select_from(User).where(User.subject == subject)) == 0
                with pytest.raises(BootstrapError):
                    await bootstrap_workspace(session, **(args | {"issuer": "https://wrong/"}), apply=True)
                result = await bootstrap_workspace(session, **args, apply=True)
                user = await session.get(User, result.user_id)
                assert user.issuer == args["issuer"] and user.subject == subject
                membership = await session.scalar(select(WorkspaceMembership).where(
                    WorkspaceMembership.tenant_id == tenant.id, WorkspaceMembership.user_id == user.id))
                assert membership.role == "ADMIN" and membership.is_active
                grants = (await session.scalars(select(DocumentACL).where(DocumentACL.tenant_id == tenant.id))).all()
                assert {(g.principal_type, g.principal_id, g.permission) for g in grants} == {
                    (DocumentACLPrincipalType.USER, user.id, DocumentPermission.ADMIN),
                    (DocumentACLPrincipalType.GROUP, group_id, DocumentPermission.READ),
                }
                assert await session.scalar(select(func.count()).select_from(DocumentACL).where(
                    DocumentACL.tenant_id == other.id, DocumentACL.principal_id == local_id)) == 1
                repeated = await bootstrap_workspace(session, **args, apply=True)
                assert repeated.user_id == user.id and repeated.grants_to_transfer == 0
                assert (await session.get(Document, doc.id)).title == "Saved"
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_bootstrap_rejects_a_second_admin():
    from app.api.bootstrap import BootstrapError, bootstrap_workspace

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Local", slug=uuid4().hex)
                admin = User(issuer="https://test/", subject=uuid4().hex)
                session.add_all([tenant, admin])
                await session.flush()
                session.add(WorkspaceMembership(tenant_id=tenant.id, user_id=admin.id, role="ADMIN"))
                await session.flush()
                for apply in (False, True):
                    with pytest.raises(BootstrapError):
                        await bootstrap_workspace(session, issuer=admin.issuer, configured_issuer=admin.issuer,
                            subject=uuid4().hex, workspace_slug=tenant.slug, workspace_name=tenant.name,
                            local_principal_id=uuid4(), apply=apply)
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_bootstrap_rejects_conflicting_existing_membership():
    from app.api.bootstrap import BootstrapError, bootstrap_workspace

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Local", slug=uuid4().hex)
                user = User(issuer="https://test/", subject=uuid4().hex)
                session.add_all([tenant, user])
                await session.flush()
                session.add(WorkspaceMembership(tenant_id=tenant.id, user_id=user.id, role="MEMBER"))
                await session.flush()
                with pytest.raises(BootstrapError):
                    await bootstrap_workspace(session, issuer=user.issuer, configured_issuer=user.issuer, subject=user.subject,
                        workspace_slug=tenant.slug, workspace_name=tenant.name, local_principal_id=uuid4(), apply=True)
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())

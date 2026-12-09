import asyncio
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.auth import VerifiedIdentity
from app.api.routes.users import current_user
from app.db.models import Tenant, User, WorkspaceMembership


def test_me_filters_disabled_users_memberships_and_workspaces():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        user_id, tenant_ids = None, []
        try:
            async with factory.begin() as session:
                user = User(issuer="https://test/", subject=uuid4().hex, display_name="A")
                tenants = [Tenant(name=f"Team {i}", slug=uuid4().hex, is_active=i != 2) for i in range(3)]
                session.add_all([user, *tenants])
                await session.flush()
                user_id, tenant_ids = user.id, [tenant.id for tenant in tenants]
                session.add_all([WorkspaceMembership(tenant_id=tenant.id, user_id=user.id, role="MEMBER", is_active=i != 1)
                                 for i, tenant in enumerate(tenants)])
                identity = VerifiedIdentity(issuer=user.issuer, subject=user.subject)
            verifier = Mock()
            verifier.verify.return_value = identity
            request = SimpleNamespace(headers={"authorization": "Bearer valid"}, app=SimpleNamespace(
                state=SimpleNamespace(database=SimpleNamespace(session_factory=factory), auth0_verifier=verifier)))
            response = await current_user(request)
            assert [item.workspace_id for item in response.workspaces] == [tenant_ids[0]]
            async with factory.begin() as session:
                (await session.get(User, user_id)).is_active = False
            with pytest.raises(HTTPException) as caught:
                await current_user(request)
            assert caught.value.status_code == 401
        finally:
            if user_id is not None:
                async with factory.begin() as session:
                    await session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == user_id))
                    await session.execute(delete(User).where(User.id == user_id))
                    await session.execute(delete(Tenant).where(Tenant.id.in_(tenant_ids)))
            await engine.dispose()

    asyncio.run(check())

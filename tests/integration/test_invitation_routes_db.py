import asyncio
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.auth import InvalidAccessToken, UserInfoUnavailable, VerifiedIdentity
from app.api.routes.users import router
from app.db.models import AccessAudit, Tenant, User, WorkspaceInvitation, WorkspaceMembership


def test_invitation_routes_require_admin_and_verified_recipient(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tenant_id, user_ids = None, []
        invited_subject = uuid4().hex
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Team", slug=uuid4().hex)
                users = [User(issuer="https://test/", subject=uuid4().hex) for _ in range(2)]
                session.add_all([tenant, *users])
                await session.flush()
                tenant_id, user_ids = tenant.id, [u.id for u in users]
                subjects = [u.subject for u in users]
                session.add_all([WorkspaceMembership(tenant_id=tenant_id, user_id=user_ids[0], role="ADMIN"),
                                 WorkspaceMembership(tenant_id=tenant_id, user_id=user_ids[1], role="MEMBER")])
            app = FastAPI()
            app.include_router(router)
            app.state.database = SimpleNamespace(session_factory=factory)
            app.state.auth0_verifier = Mock()
            def verify(token):
                if token not in {"admin", "member"}:
                    raise InvalidAccessToken("Invalid access token.")
                return VerifiedIdentity(issuer="https://test/", subject=subjects[0 if token == "admin" else 1])
            app.state.auth0_verifier.verify.side_effect = verify

            async def user_info(token, **_kwargs):
                if token == "down":
                    raise UserInfoUnavailable("private details")
                if token == "bad":
                    raise InvalidAccessToken("private details")
                email = "wrong@example.com" if token == "wrong" else "new@example.com"
                return VerifiedIdentity(issuer="https://test/", subject=invited_subject), email
            monkeypatch.setattr("app.api.routes.users.get_verified_email", user_info)
            admin_headers = {"Authorization": "Bearer admin", "X-Workspace-ID": str(tenant_id)}
            member_headers = admin_headers | {"Authorization": "Bearer member"}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                path = f"/workspaces/{tenant_id}/invitations"
                body = {"email": "new@example.com", "role": "MEMBER"}
                assert (await client.post(path, headers=member_headers, json=body)).status_code == 403
                assert (await client.post(path, headers={"X-API-Key": "local"}, json=body)).status_code == 401
                assert (await client.post(f"/workspaces/{uuid4()}/invitations", headers=admin_headers, json=body)).status_code == 404
                created = await client.post(path, headers=admin_headers, json=body)
                assert created.status_code == 201
                assert created.headers["cache-control"] == "no-store"
                secret = created.json()["secret"]
                for token, expected in [("bad", 401), ("down", 503), ("wrong", 400)]:
                    response = await client.post("/invitations/accept", headers={"Authorization": f"Bearer {token}"},
                                                 json={"secret": secret})
                    assert response.status_code == expected and "private details" not in response.text
                response = await client.post("/invitations/accept", headers={"Authorization": "Bearer recipient"},
                                             json={"secret": secret})
                assert response.status_code == 200 and response.json()["workspace_id"] == str(tenant_id)
                assert (await client.post("/invitations/accept", headers={"Authorization": "Bearer recipient"},
                                          json={"secret": secret})).status_code == 400
        finally:
            if tenant_id is not None:
                async with factory.begin() as session:
                    await session.execute(delete(AccessAudit).where(AccessAudit.tenant_id == tenant_id))
                    await session.execute(delete(WorkspaceInvitation).where(WorkspaceInvitation.tenant_id == tenant_id))
                    await session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.tenant_id == tenant_id))
                    await session.execute(delete(User).where((User.id.in_(user_ids)) | (User.subject == invited_subject)))
                    await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
            await engine.dispose()

    asyncio.run(check())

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

from app.api.auth import InvalidAccessToken, VerifiedIdentity
from app.api.routes.users import router
from app.db.models import (
    AccessAudit,
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    Tenant,
    User,
    WorkspaceInvitation,
    WorkspaceMembership,
)


def test_member_and_document_access_routes_enforce_admin_rights():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tenant_id, user_ids = None, []
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Team", slug=uuid4().hex)
                users = [User(issuer="https://test/", subject=uuid4().hex, display_name=f"User {i}") for i in range(2)]
                session.add_all([tenant, *users])
                await session.flush()
                tenant_id, user_ids = tenant.id, [u.id for u in users]
                subjects = [u.subject for u in users]
                doc = Document(tenant_id=tenant_id, title="Private")
                session.add_all([doc, WorkspaceMembership(tenant_id=tenant_id, user_id=user_ids[0], role="ADMIN"),
                                 WorkspaceMembership(tenant_id=tenant_id, user_id=user_ids[1], role="MEMBER")])
                await session.flush()
                doc_id = doc.id
                session.add(DocumentACL(tenant_id=tenant_id, document_id=doc_id, principal_type=DocumentACLPrincipalType.USER,
                                        principal_id=user_ids[0], permission=DocumentPermission.ADMIN))
                session.add(DocumentACL(tenant_id=tenant_id, document_id=doc_id, principal_type=DocumentACLPrincipalType.USER,
                                        principal_id=user_ids[1], permission=DocumentPermission.ADMIN))
            app = FastAPI()
            app.include_router(router)
            app.state.database = SimpleNamespace(session_factory=factory)
            app.state.auth0_verifier = Mock()
            def verify(token):
                if token not in {"admin", "member"}:
                    raise InvalidAccessToken("Invalid access token.")
                return VerifiedIdentity(issuer="https://test/", subject=subjects[0 if token == "admin" else 1])
            app.state.auth0_verifier.verify.side_effect = verify
            admin = {"Authorization": "Bearer admin", "X-Workspace-ID": str(tenant_id)}
            member = admin | {"Authorization": "Bearer member"}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                workspace_path = f"/workspaces/{tenant_id}"
                assert (await client.patch(workspace_path, headers=member, json={"name": "Wrong"})).status_code == 403
                assert (await client.patch(f"/workspaces/{uuid4()}", headers=admin, json={"name": "Wrong"})).status_code == 404
                for bad in ("", "   ", "x" * 201):
                    assert (await client.patch(workspace_path, headers=admin, json={"name": bad})).status_code == 422
                renamed = await client.patch(workspace_path, headers=admin, json={"name": "  New name  "})
                assert renamed.status_code == 200
                assert (await client.get("/me", headers=member)).json()["workspaces"][0]["name"] == "New name"
                members_path = f"/workspaces/{tenant_id}/members"
                assert (await client.get(members_path, headers=member)).status_code == 403
                assert (await client.get(f"/documents/{doc_id}/access", headers=member)).status_code == 404
                assert (await client.delete(f"/documents/{doc_id}/access/{user_ids[0]}", headers=member)).status_code == 404
                async with factory.begin() as session:
                    await session.execute(delete(DocumentACL).where(DocumentACL.document_id == doc_id,
                                                                    DocumentACL.principal_id == user_ids[1]))
                response = await client.get(members_path + "?limit=1", headers=admin)
                assert response.status_code == 200 and len(response.json()["members"]) == 1
                assert response.json()["next_after"] is not None
                assert (await client.patch(f"{members_path}/{user_ids[1]}", headers=member,
                                           json={"role": "ADMIN", "is_active": True})).status_code == 403
                assert (await client.patch(f"{members_path}/{user_ids[1]}", headers=admin,
                                           json={"role": "MEMBER", "is_active": "false"})).status_code == 422
                invite = await client.post(f"/workspaces/{tenant_id}/invitations", headers=admin,
                                           json={"email": "new@example.com", "role": "MEMBER"})
                assert invite.status_code == 201
                revoke = f"/workspaces/{tenant_id}/invitations/{invite.json()['invitation_id']}"
                assert (await client.delete(revoke, headers=member)).status_code == 403
                assert (await client.delete(revoke, headers=admin)).status_code == 204
                assert (await client.patch(f"{members_path}/{user_ids[1]}", headers=admin,
                                           json={"role": "ADMIN", "is_active": True})).status_code == 200
                access = f"/documents/{doc_id}/access"
                assert (await client.get(access, headers=member)).status_code == 200
                assert (await client.delete(f"{access}/{user_ids[0]}", headers=admin)).status_code == 404
                for permission in ("ADMIN", "WRITE"):
                    assert (await client.put(f"{access}/{user_ids[1]}", headers=admin,
                                            json={"permission": permission})).status_code in (404, 422)
                assert (await client.put(f"{access}/{user_ids[1]}", headers=admin,
                                        json={"permission": "READ"})).status_code == 204
                assert (await client.get(access, headers=member)).status_code == 200
                assert (await client.delete(f"{access}/{user_ids[0]}", headers=admin)).status_code == 404
                assert (await client.delete(f"{access}/{user_ids[1]}", headers=member)).status_code == 204
                assert (await client.get(f"/workspaces/{uuid4()}/members", headers=admin)).status_code == 404
        finally:
            if tenant_id is not None:
                async with factory.begin() as session:
                    await session.execute(delete(AccessAudit).where(AccessAudit.tenant_id == tenant_id))
                    await session.execute(delete(WorkspaceInvitation).where(WorkspaceInvitation.tenant_id == tenant_id))
                    await session.execute(delete(DocumentACL).where(DocumentACL.tenant_id == tenant_id))
                    await session.execute(delete(Document).where(Document.tenant_id == tenant_id))
                    await session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.tenant_id == tenant_id))
                    await session.execute(delete(User).where(User.id.in_(user_ids)))
                    await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
            await engine.dispose()

    asyncio.run(check())

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.auth import InvalidAccessToken, TokenKeysUnavailable, VerifiedIdentity
from app.db.models import Tenant, User, WorkspaceMembership


def make_client(user=None, memberships=()):
    from app.api.routes.users import router

    session = Mock()
    session.scalar = AsyncMock(return_value=user)
    result = Mock()
    result.all.return_value = memberships
    session.execute = AsyncMock(return_value=result)

    @asynccontextmanager
    async def begin():
        yield session

    app = FastAPI()
    app.include_router(router)
    app.state.database = SimpleNamespace(session_factory=SimpleNamespace(begin=begin))
    app.state.auth0_verifier = Mock()
    app.state.auth0_verifier.verify.return_value = VerifiedIdentity(issuer="https://test/", subject="auth0|123")
    return TestClient(app), app.state.auth0_verifier, session


def test_me_returns_only_the_authenticated_user_and_workspaces():
    user = User(id=uuid4(), issuer="https://test/", subject="auth0|123", display_name="A", is_active=True)
    tenant = Tenant(id=uuid4(), name="Team", slug="team", is_active=True)
    membership = WorkspaceMembership(tenant_id=tenant.id, user_id=user.id, role="MEMBER", is_active=True)
    client, verifier, session = make_client(user, [(membership, tenant)])
    response = client.get("/me", headers={"Authorization": "Bearer signed-token"})
    assert response.status_code == 200
    assert response.json() == {"user_id": str(user.id), "display_name": "A",
                               "workspaces": [{"workspace_id": str(tenant.id), "name": "Team", "role": "MEMBER"}]}
    verifier.verify.assert_called_once_with("signed-token")
    sql = str(session.execute.await_args.args[0]).lower()
    assert "is_active" in sql and "workspace_memberships" in sql and "tenants" in sql


def test_me_rejects_missing_bad_or_unknown_identity():
    client, verifier, _ = make_client()
    assert client.get("/me").status_code == 401
    assert client.get("/me", headers={"Authorization": "Basic value"}).status_code == 401
    verifier.verify.side_effect = InvalidAccessToken("private")
    assert client.get("/me", headers={"Authorization": "Bearer bad"}).status_code == 401
    verifier.verify.side_effect = None
    assert client.get("/me", headers={"Authorization": "Bearer valid"}).status_code == 401


def test_me_hides_provider_and_database_failures():
    from sqlalchemy.exc import SQLAlchemyError

    client, verifier, session = make_client()
    verifier.verify.side_effect = TokenKeysUnavailable("private provider details")
    result = client.get("/me", headers={"Authorization": "Bearer token"})
    assert result.status_code == 503 and "private" not in result.text
    verifier.verify.side_effect = None
    session.scalar.side_effect = SQLAlchemyError("private database details")
    result = client.get("/me", headers={"Authorization": "Bearer token"})
    assert result.status_code == 503 and "private" not in result.text

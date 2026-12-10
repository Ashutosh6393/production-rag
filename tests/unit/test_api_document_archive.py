from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.routes import documents as document_routes
from app.config import Settings
from app.db.models import Document


class Session:
    def __init__(self, document):
        self.document = document
        self.statements = []

    async def scalar(self, statement):
        self.statements.append(statement)
        return self.document

    async def execute(self, statement):
        self.statements.append(statement)
        return type("Result", (), {"all": lambda self: []})()

    def in_transaction(self):
        return True

    async def flush(self):
        pass


def make_client(document, *, auth_mode="local"):
    session = Session(document)

    @asynccontextmanager
    async def begin():
        yield session

    app = FastAPI()
    app.include_router(document_routes.router)
    app.state.settings = Settings(
        _env_file=None, auth_mode=auth_mode,
        local_api_key=SecretStr("test-local-api-key") if auth_mode == "local" else None,
        auth0_domain="example.auth0.com" if auth_mode == "auth0" else None,
        auth0_audience="api" if auth_mode == "auth0" else None,
        auth0_client_id="client" if auth_mode == "auth0" else None,
        auth0_required_scope="rag:access" if auth_mode == "auth0" else None,
    )
    app.state.database = SimpleNamespace(session_factory=SimpleNamespace(begin=begin))
    return TestClient(app), session


def test_local_admin_can_archive_document_and_repeat_safely(monkeypatch):
    document = Document(id=uuid4(), tenant_id=uuid4(), title="notes")
    client, session = make_client(document)
    response = client.delete(f"/documents/{document.id}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 202
    assert document.archived_at is not None
    assert "FOR UPDATE" in str(session.statements[0]).upper()

    response = client.delete(f"/documents/{document.id}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 202


def test_archive_requires_local_api_key():
    client, session = make_client(Document(id=uuid4(), tenant_id=uuid4(), title="notes"))
    assert client.delete(f"/documents/{uuid4()}").status_code == 401
    assert not session.statements


def test_workspace_member_cannot_archive_document(monkeypatch):
    document = Document(id=uuid4(), tenant_id=uuid4(), title="notes")
    client, session = make_client(document, auth_mode="auth0")
    monkeypatch.setattr(document_routes, "verified_workspace", lambda request: _async_result(
        SimpleNamespace(tenant_id=document.tenant_id, user_id=uuid4())))
    monkeypatch.setattr(document_routes, "active_membership", lambda *args, **kwargs: _async_result(
        SimpleNamespace(role="MEMBER")))

    response = client.delete(f"/documents/{document.id}")
    assert response.status_code == 403
    assert document.archived_at is None
    assert len(session.statements) == 1
    assert "FOR UPDATE" in str(session.statements[0]).upper()


def test_workspace_admin_can_archive_document(monkeypatch):
    document = Document(id=uuid4(), tenant_id=uuid4(), title="notes")
    client, session = make_client(document, auth_mode="auth0")
    monkeypatch.setattr(document_routes, "verified_workspace", lambda request: _async_result(
        SimpleNamespace(tenant_id=document.tenant_id, user_id=uuid4())))
    monkeypatch.setattr(document_routes, "active_membership", lambda *args, **kwargs: _async_result(
        SimpleNamespace(role="ADMIN")))

    response = client.delete(f"/documents/{document.id}")
    assert response.status_code == 202
    assert document.archived_at is not None
    assert "FOR UPDATE" in str(session.statements[0]).upper()


def _async_result(value):
    async def result(*args, **kwargs):
        return value
    return result()

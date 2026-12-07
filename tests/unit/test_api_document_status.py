from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes.documents import router
from app.config import Settings
from app.db.models import Document, DocumentVersion, DocumentVersionStatus


class Session:
    def __init__(self, document=None, version=None, fail=False):
        self.document, self.version, self.fail = document, version, fail
        self.statements = []

    async def scalar(self, statement):
        self.statements.append(statement)
        if self.fail:
            raise SQLAlchemyError("private database details")
        return self.document if len(self.statements) == 1 else self.version


def make_client(document=None, version=None, fail=False):
    session = Session(document, version, fail)

    @asynccontextmanager
    async def begin():
        yield session

    app = FastAPI()
    app.include_router(router)
    app.state.settings = Settings(_env_file=None, local_api_key=SecretStr("test-local-api-key"))
    app.state.database = SimpleNamespace(session_factory=SimpleNamespace(begin=begin))
    return TestClient(app), session


def test_document_status_requires_local_key():
    client, session = make_client()
    assert client.get(f"/documents/{uuid4()}").status_code == 401
    assert client.get(f"/documents/{uuid4()}", headers={"X-API-Key": "wrong"}).status_code == 401
    assert not session.statements


def test_missing_or_unauthorized_document_returns_not_found():
    client, session = make_client()
    response = client.get(f"/documents/{uuid4()}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 404
    sql = str(session.statements[0].compile(compile_kwargs={"literal_binds": True}))
    assert "document_acls" in sql and "tenants.is_active IS true" in sql
    assert "documents.archived_at IS NULL" in sql and "document_acls.principal_id" in sql
    assert "document_acls.permission IN ('READ', 'ADMIN')" in sql
    assert len(session.statements) == 1


def test_authorized_document_returns_safe_latest_status():
    tenant_id, doc_id, version_id = uuid4(), uuid4(), uuid4()
    document = Document(id=doc_id, tenant_id=tenant_id, title="notes", published_version_id=version_id)
    version = DocumentVersion(id=version_id, tenant_id=tenant_id, document_id=doc_id, version_number=2,
                              status=DocumentVersionStatus.READY, original_filename="notes.txt",
                              source_object_key="private-storage-path")
    client, session = make_client(document, version)
    response = client.get(f"/documents/{doc_id}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 200
    assert response.json() == {"document_id": str(doc_id), "title": "notes", "published_version_id": str(version_id),
                               "latest_version": {"version_id": str(version_id), "version_number": 2,
                                                  "status": "READY", "original_filename": "notes.txt"}}
    assert "private-storage-path" not in response.text
    sql = str(session.statements[1].compile(compile_kwargs={"literal_binds": True})).lower()
    assert "document_versions.tenant_id" in sql and "document_versions.document_id" in sql
    assert "order by" in sql and "limit 1" in sql


def test_document_without_a_version_is_valid():
    document = Document(id=uuid4(), tenant_id=uuid4(), title="draft")
    client, _ = make_client(document)
    response = client.get(f"/documents/{document.id}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 200
    assert response.json()["latest_version"] is None
    assert response.json()["published_version_id"] is None


def test_database_failure_returns_safe_error():
    client, _ = make_client(fail=True)
    response = client.get(f"/documents/{uuid4()}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 503
    assert "private" not in response.text

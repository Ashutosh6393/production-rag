from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes.documents import router
from app.config import Settings
from app.db.models import Document


class Session:
    def __init__(self, documents=(), fail=False):
        self.documents, self.fail = documents, fail
        self.statement = None

    async def scalars(self, statement):
        self.statement = statement
        if self.fail:
            raise SQLAlchemyError("private database details")
        return self.documents


def make_client(documents=(), fail=False):
    session = Session(documents, fail)

    @asynccontextmanager
    async def begin():
        yield session

    app = FastAPI()
    app.include_router(router)
    app.state.settings = Settings(_env_file=None, local_api_key=SecretStr("test-local-api-key"))
    app.state.database = SimpleNamespace(session_factory=SimpleNamespace(begin=begin))
    return TestClient(app), session


def test_list_requires_access_key():
    client, session = make_client()
    assert client.get("/documents").status_code == 401
    assert client.get("/documents", headers={"X-API-Key": "wrong"}).status_code == 401
    assert session.statement is None


def test_list_returns_bounded_page_and_next_cursor():
    tenant_id = uuid4()
    docs = [Document(id=UUID(int=n), tenant_id=tenant_id, title=f"Doc {n}") for n in (2, 3, 4)]
    client, session = make_client(docs)
    response = client.get("/documents?limit=2&after=00000000-0000-0000-0000-000000000001",
                          headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 200
    assert response.json() == {"documents": [
        {"document_id": str(docs[0].id), "title": "Doc 2", "published_version_id": None},
        {"document_id": str(docs[1].id), "title": "Doc 3", "published_version_id": None}],
        "next_after": str(docs[1].id)}
    sql = str(session.statement.compile(compile_kwargs={"literal_binds": True}))
    assert "document_acls" in sql and "tenants.is_active IS true" in sql
    assert "documents.archived_at IS NULL" in sql and "document_acls.principal_id" in sql
    assert "document_acls.permission IN ('READ', 'ADMIN')" in sql
    assert "ORDER BY documents.id" in sql and "LIMIT 3" in sql
    assert "documents.id >" in sql


def test_list_last_page_has_no_cursor():
    doc = Document(id=uuid4(), tenant_id=uuid4(), title="Only")
    client, _ = make_client([doc])
    response = client.get("/documents?limit=2", headers={"X-API-Key": "test-local-api-key"})
    assert response.json()["next_after"] is None


def test_list_rejects_bad_parameters():
    client, _ = make_client()
    headers = {"X-API-Key": "test-local-api-key"}
    for query in ("limit=0", "limit=101", "after=invalid"):
        assert client.get(f"/documents?{query}", headers=headers).status_code == 422


def test_database_failure_returns_safe_error():
    client, _ = make_client(fail=True)
    response = client.get("/documents", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 503
    assert "private" not in response.text

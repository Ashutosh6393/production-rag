from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from app.answering.schemas import AnswerCitation
from app.api.routes.search import router
from app.config import Settings
from app.db.models.document_version import DocumentVersion
from app.db.models.enums import DocumentVersionStatus


class FakeSession:
    def __init__(self, version: DocumentVersion | None, fail: bool = False) -> None:
        self.version = version
        self.fail = fail
        self.statement = None

    async def scalar(self, statement):
        self.statement = statement
        if self.fail:
            raise SQLAlchemyError("database unavailable")
        return self.version


class FakeSessionFactory:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return None


def make_client(monkeypatch, version: DocumentVersion | None = None, fail: bool = False):
    session = FakeSession(version, fail)
    app = FastAPI()
    app.include_router(router)
    app.state.settings = Settings(
        _env_file=None,
        local_api_key=SecretStr("test-local-api-key"),
        openai_api_key=SecretStr("test-openai-api-key"),
    )
    app.state.database = SimpleNamespace(session_factory=SimpleNamespace(begin=lambda: FakeSessionFactory(session)))
    app.state.vector_store = Mock()
    retrieval = Mock()
    answer = Mock()
    client = Mock()
    monkeypatch.setattr(
        "app.api.routes.search.build_search_services",
        lambda *_args: (client, retrieval, answer),
    )
    return TestClient(app), session, retrieval, answer, client


def test_search_requires_correct_local_api_key(monkeypatch) -> None:
    http, *_ = make_client(monkeypatch)

    response = http.post("/search", json={"document_id": str(UUID(int=1)), "query": "hello"})

    assert response.status_code == 401


def test_search_rejects_empty_query(monkeypatch) -> None:
    http, *_ = make_client(monkeypatch)

    response = http.post(
        "/search",
        headers={"X-API-Key": "test-local-api-key"},
        json={"document_id": str(UUID(int=1)), "query": "  "},
    )

    assert response.status_code == 422


def test_search_denies_missing_or_unpublished_document_before_retrieval(monkeypatch) -> None:
    http, session, retrieval, answer, _client = make_client(monkeypatch)

    response = http.post(
        "/search",
        headers={"X-API-Key": "test-local-api-key"},
        json={"document_id": str(UUID(int=1)), "query": "hello"},
    )

    assert response.status_code == 404
    retrieval.retrieve.assert_not_called()
    answer.answer.assert_not_called()
    assert "document_acls" in str(session.statement)
    assert "published_version_id" in str(session.statement)
    sql = str(session.statement.compile(compile_kwargs={"literal_binds": True}))
    assert "READY" in sql
    assert "archived_at IS NULL" in sql
    assert "tenants.is_active IS true" in sql
    assert "document_acls.principal_id" in sql
    assert "document_acls.permission IN ('READ', 'ADMIN')" in sql


def test_search_uses_authorized_published_version_and_returns_citations(monkeypatch) -> None:
    version = DocumentVersion(
        tenant_id=UUID(int=10),
        document_id=UUID(int=20),
        version_number=1,
        status=DocumentVersionStatus.READY,
    )
    version.id = UUID(int=30)
    http, _session, retrieval, answer, client = make_client(monkeypatch, version)
    retrieval.retrieve.return_value = ["evidence"]
    answer.answer.return_value = SimpleNamespace(
        answer="A supported answer.",
        citations=[
            AnswerCitation(
                document_id=str(version.document_id),
                chunk_id="chunk-1",
                source_name="guide.pdf",
                page_numbers=(2,),
            )
        ],
    )

    response = http.post(
        "/search",
        headers={"X-API-Key": "test-local-api-key"},
        json={"document_id": str(version.document_id), "query": "What does it say?"},
    )

    assert response.status_code == 200
    assert response.json()["answer"] == "A supported answer."
    assert response.json()["citations"][0]["page_numbers"] == [2]
    retrieval.retrieve.assert_called_once_with(
        "What does it say?",
        tenant_id=str(version.tenant_id),
        document_id=str(version.document_id),
        version_id=str(version.id),
        limit=5,
    )
    client.close.assert_called_once()


def test_search_uses_published_attempt_id(monkeypatch) -> None:
    version = DocumentVersion(tenant_id=UUID(int=10), document_id=UUID(int=20), version_number=1,
                              status=DocumentVersionStatus.READY)
    version.id = UUID(int=30)
    version.search_write_id = UUID(int=40)
    http, _, retrieval, answer, _ = make_client(monkeypatch, version)
    retrieval.retrieve.return_value = []
    answer.answer.return_value = SimpleNamespace(answer=None, citations=[])
    response = http.post("/search", headers={"X-API-Key": "test-local-api-key"},
                         json={"document_id": str(version.document_id), "query": "hello"})
    assert response.status_code == 200
    assert response.json()["version_id"] == str(version.id)
    assert retrieval.retrieve.call_args.kwargs["version_id"] == str(version.search_write_id)


def test_search_returns_no_answer_when_evidence_does_not_support_query(monkeypatch) -> None:
    version = DocumentVersion(
        tenant_id=UUID(int=10),
        document_id=UUID(int=20),
        version_number=1,
        status=DocumentVersionStatus.READY,
    )
    version.id = UUID(int=30)
    http, _session, retrieval, answer, _client = make_client(monkeypatch, version)
    retrieval.retrieve.return_value = []
    answer.answer.return_value = SimpleNamespace(answer=None, citations=[])

    response = http.post(
        "/search",
        headers={"X-API-Key": "test-local-api-key"},
        json={"document_id": str(version.document_id), "query": "Unknown?"},
    )

    assert response.status_code == 200
    assert response.json()["answer"] is None
    assert response.json()["citations"] == []
    answer.answer.assert_called_once_with("Unknown?", [])


def test_search_returns_service_error_when_access_lookup_fails(monkeypatch) -> None:
    http, _session, retrieval, answer, _client = make_client(monkeypatch, fail=True)

    response = http.post(
        "/search",
        headers={"X-API-Key": "test-local-api-key"},
        json={"document_id": str(UUID(int=1)), "query": "hello"},
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "Search is temporarily unavailable."}
    retrieval.retrieve.assert_not_called()
    answer.answer.assert_not_called()

from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes.jobs import router
from app.config import Settings
from app.db.models import IngestionJob, IngestionJobStatus


class Session:
    def __init__(self, job=None, fail=False):
        self.job = job
        self.fail = fail
        self.statement = None

    async def scalar(self, statement):
        self.statement = statement
        if self.fail:
            raise SQLAlchemyError("private database details")
        return self.job


class Transaction:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *args):
        return None


def make_client(job=None, fail=False):
    session = Session(job, fail)
    app = FastAPI()
    app.include_router(router)
    app.state.settings = Settings(_env_file=None, local_api_key=SecretStr("test-local-api-key"))
    app.state.database = SimpleNamespace(session_factory=SimpleNamespace(begin=lambda: Transaction(session)))
    return TestClient(app), session


def test_status_requires_local_key():
    client, session = make_client()
    assert client.get(f"/jobs/{uuid4()}").status_code == 401
    assert client.get(f"/jobs/{uuid4()}", headers={"X-API-Key": "wrong"}).status_code == 401
    assert session.statement is None


def test_missing_or_unauthorized_job_returns_not_found():
    client, session = make_client()
    response = client.get(f"/jobs/{uuid4()}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 404
    sql = str(session.statement.compile(compile_kwargs={"literal_binds": True}))
    assert "document_acls" in sql and "tenants.is_active IS true" in sql
    assert "documents.archived_at IS NULL" in sql and "document_acls.principal_id" in sql
    assert "document_acls.permission IN ('READ', 'ADMIN')" in sql


def test_authorized_job_returns_safe_status():
    job = IngestionJob(id=uuid4(), tenant_id=uuid4(), document_id=uuid4(), document_version_id=uuid4(),
                       status=IngestionJobStatus.RUNNING, attempt_count=1, max_attempts=3,
                       last_error_message="private text")
    client, _ = make_client(job)
    response = client.get(f"/jobs/{job.id}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 200
    assert response.json() == {"job_id": str(job.id), "document_id": str(job.document_id),
                               "version_id": str(job.document_version_id), "status": "RUNNING",
                               "attempt_count": 1, "max_attempts": 3, "error_code": None, "retry_at": None}


def test_pending_download_retry_shows_safe_code_and_retry_time():
    available = datetime.now(UTC) + timedelta(seconds=30)
    job = IngestionJob(id=uuid4(), tenant_id=uuid4(), document_id=uuid4(), document_version_id=uuid4(),
                       status=IngestionJobStatus.PENDING, attempt_count=1, max_attempts=3,
                       available_at=available, last_error_code="DOWNLOAD_FAILED", last_error_message="private text")
    client, _ = make_client(job)
    response = client.get(f"/jobs/{job.id}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 200
    assert response.json()["error_code"] == "DOWNLOAD_FAILED"
    assert datetime.fromisoformat(response.json()["retry_at"]) == available
    assert "private text" not in response.text


def test_unknown_or_stale_errors_are_not_exposed():
    for status, code in [(IngestionJobStatus.FAILED, "private error"),
                         (IngestionJobStatus.SUCCEEDED, "DOWNLOAD_FAILED")]:
        job = IngestionJob(id=uuid4(), tenant_id=uuid4(), document_id=uuid4(), document_version_id=uuid4(),
                           status=status, attempt_count=1, max_attempts=3, available_at=datetime.now(UTC),
                           last_error_code=code, last_error_message="private text")
        client, _ = make_client(job)
        response = client.get(f"/jobs/{job.id}", headers={"X-API-Key": "test-local-api-key"})
        assert response.status_code == 200
        assert response.json()["error_code"] is None and response.json()["retry_at"] is None
        assert "private" not in response.text


def test_failed_job_shows_only_known_error_code():
    job = IngestionJob(id=uuid4(), tenant_id=uuid4(), document_id=uuid4(), document_version_id=uuid4(),
                       status=IngestionJobStatus.FAILED, attempt_count=3, max_attempts=3,
                       last_error_code="PROCESSING_FAILED", last_error_message="private text")
    client, _ = make_client(job)
    response = client.get(f"/jobs/{job.id}", headers={"X-API-Key": "test-local-api-key"})
    assert response.json()["error_code"] == "PROCESSING_FAILED"
    assert response.json()["retry_at"] is None
    assert "private" not in response.text


def test_database_failure_returns_safe_error():
    client, _ = make_client(fail=True)
    response = client.get(f"/jobs/{uuid4()}", headers={"X-API-Key": "test-local-api-key"})
    assert response.status_code == 503
    assert "private" not in response.text
from datetime import UTC, datetime, timedelta

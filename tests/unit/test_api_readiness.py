from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

import app.api.app as api_app
from app.config import Settings
from app.db.exceptions import DatabaseConfigurationError
from app.vector_store.exceptions import VectorStoreConnectionError, VectorStoreOperationError


class FakeConnection:
    async def execute(self, statement) -> None:
        assert str(statement) == "SELECT 1"


class FakeEngine:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    @asynccontextmanager
    async def connect(self):
        if self.error is not None:
            raise self.error
        yield FakeConnection()


class FakeDatabase:
    def __init__(self, error: Exception | None = None) -> None:
        self.engine = FakeEngine(error)
        self.dispose = AsyncMock()


class FakeQdrant:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.close = Mock()

    def health_check(self) -> bool:
        if self.error is not None:
            raise self.error
        return True


def _use_fake_services(monkeypatch, database: FakeDatabase, qdrant: FakeQdrant) -> None:
    settings = Settings(
        database_url="postgresql+asyncpg://user:pass@localhost:5432/test",
        local_api_key="readiness-test-key",
    )
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)
    monkeypatch.setattr(api_app, "Database", lambda _: database)
    monkeypatch.setattr(api_app, "QdrantClientManager", lambda _: qdrant)


def test_readiness_reports_both_services_ready_and_closes_them(monkeypatch) -> None:
    database = FakeDatabase()
    qdrant = FakeQdrant()
    _use_fake_services(monkeypatch, database, qdrant)

    with TestClient(api_app.app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "services": {"database": "ready", "qdrant": "ready"},
    }
    database.dispose.assert_called_once()
    qdrant.close.assert_called_once()


def test_readiness_reports_database_failure_without_exposing_details(monkeypatch) -> None:
    database = FakeDatabase(SQLAlchemyError("connection details must stay private"))
    qdrant = FakeQdrant()
    _use_fake_services(monkeypatch, database, qdrant)

    with TestClient(api_app.app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "services": {"database": "unavailable", "qdrant": "ready"},
    }
    assert "connection details" not in response.text


def test_readiness_reports_qdrant_failure(monkeypatch) -> None:
    database = FakeDatabase()
    qdrant = FakeQdrant(VectorStoreConnectionError("connection details must stay private"))
    _use_fake_services(monkeypatch, database, qdrant)

    with TestClient(api_app.app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "services": {"database": "ready", "qdrant": "unavailable"},
    }


def test_liveness_stays_healthy_when_database_is_down(monkeypatch) -> None:
    database = FakeDatabase(SQLAlchemyError("database is down"))
    qdrant = FakeQdrant()
    _use_fake_services(monkeypatch, database, qdrant)

    with TestClient(api_app.app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_startup_closes_database_if_qdrant_client_cannot_start(monkeypatch) -> None:
    database = FakeDatabase()
    settings = Settings(
        database_url="postgresql+asyncpg://user:pass@localhost:5432/test",
        local_api_key="readiness-test-key",
    )
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)
    monkeypatch.setattr(api_app, "Database", lambda _: database)
    monkeypatch.setattr(
        api_app,
        "QdrantClientManager",
        Mock(side_effect=VectorStoreOperationError("Qdrant setup failed")),
    )

    with pytest.raises(VectorStoreOperationError, match="Qdrant setup failed"), TestClient(api_app.app):
        pass

    database.dispose.assert_called_once()


def test_startup_reports_missing_database_url(monkeypatch) -> None:
    monkeypatch.setattr(
        api_app,
        "get_settings",
        lambda: Settings(database_url=None, local_api_key="readiness-test-key"),
    )

    with pytest.raises(DatabaseConfigurationError, match="DATABASE_URL is required"), TestClient(api_app.app):
        pass

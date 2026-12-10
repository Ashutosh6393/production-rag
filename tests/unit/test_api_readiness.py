import asyncio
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


def _use_fake_services(monkeypatch, database: FakeDatabase, qdrant: FakeQdrant, *, background=False) -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://user:pass@localhost:5432/test",
        local_api_key="readiness-test-key",
        background_processing_enabled=background,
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


def test_readiness_checks_redis_only_for_background_jobs(monkeypatch) -> None:
    database, qdrant = FakeDatabase(), FakeQdrant()
    _use_fake_services(monkeypatch, database, qdrant, background=True)
    redis_client = Mock(ping=AsyncMock(return_value=True), aclose=AsyncMock())
    create = Mock(return_value=redis_client)
    monkeypatch.setattr("redis.asyncio.Redis.from_url", create)
    with TestClient(api_app.app) as client:
        response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["services"] == {"database": "ready", "qdrant": "ready", "redis": "ready"}
    redis_client.ping.assert_awaited_once()
    redis_client.aclose.assert_awaited_once()


@pytest.mark.parametrize("failure", [False, TimeoutError("secret broker details")])
def test_readiness_reports_redis_failure_without_details(monkeypatch, failure) -> None:
    database, qdrant = FakeDatabase(), FakeQdrant()
    _use_fake_services(monkeypatch, database, qdrant, background=True)
    ping = AsyncMock(side_effect=failure) if isinstance(failure, Exception) else AsyncMock(return_value=failure)
    redis_client = Mock(ping=ping, aclose=AsyncMock())
    monkeypatch.setattr("redis.asyncio.Redis.from_url", Mock(return_value=redis_client))
    with TestClient(api_app.app) as client:
        response = client.get("/health/ready")
        assert client.get("/health").status_code == 200
    assert response.status_code == 503
    assert response.json()["services"] == {"database": "ready", "qdrant": "ready", "redis": "unavailable"}
    assert "secret" not in response.text
    redis_client.aclose.assert_awaited_once()


def test_readiness_does_not_check_redis_without_background_jobs(monkeypatch) -> None:
    _use_fake_services(monkeypatch, FakeDatabase(), FakeQdrant())
    create = Mock(side_effect=AssertionError("Redis should not be opened"))
    monkeypatch.setattr("redis.asyncio.Redis.from_url", create)
    with TestClient(api_app.app) as client:
        response = client.get("/health/ready")
    assert response.status_code == 200
    create.assert_not_called()


def test_readiness_times_out_and_closes_a_stalled_redis_client(monkeypatch) -> None:
    _use_fake_services(monkeypatch, FakeDatabase(), FakeQdrant(), background=True)

    async def stalled():
        await asyncio.Event().wait()

    redis_client = Mock(ping=AsyncMock(side_effect=stalled), aclose=AsyncMock())
    monkeypatch.setattr("redis.asyncio.Redis.from_url", Mock(return_value=redis_client))
    with TestClient(api_app.app) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    redis_client.aclose.assert_awaited_once()


def test_startup_closes_database_if_qdrant_client_cannot_start(monkeypatch) -> None:
    database = FakeDatabase()
    settings = Settings(
        _env_file=None,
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
        lambda: Settings(_env_file=None, database_url=None, local_api_key="readiness-test-key"),
    )

    with pytest.raises(DatabaseConfigurationError, match="DATABASE_URL is required"), TestClient(api_app.app):
        pass

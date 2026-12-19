import asyncio
import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest
from openai import RateLimitError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.answering.exceptions import AnswerProviderError
from app.answering.openai import OpenAIAnswerProvider
from app.config import Settings
from app.ingestion.embeddings.exceptions import EmbeddingRateLimitError
from app.ingestion.embeddings.provider import OpenAIEmbeddingProvider
from app.retrieval.query_rewrite import rewrite_query
from app.workers.monitoring import OperationsMonitor, UploadHealth


@pytest.fixture(autouse=True)
def capture_alerts(caplog):
    # Celery's in-process integration workers change the root logger level.
    caplog.set_level(logging.INFO, logger="app.monitoring")


@pytest.mark.parametrize("operation", ["embedding", "answer", "rewrite"])
@pytest.mark.parametrize(("code", "alert"), [
    ("api_key_spend_limit_exceeded", True),
    ("insufficient_quota", True),
    ("rate_limit_exceeded", False),
])
def test_actual_provider_paths_alert_only_on_spending_errors(caplog, operation, code, alert):
    response = httpx.Response(429, request=httpx.Request("POST", "https://example.invalid"))
    error = RateLimitError("Private provider error body", response=response, body={"code": code, "type": code})
    client = Mock()
    client.embeddings.create.side_effect = error
    client.responses.parse.side_effect = error

    if operation == "embedding":
        with pytest.raises(EmbeddingRateLimitError):
            OpenAIEmbeddingProvider(client).embed(["Private document text"])
    elif operation == "answer":
        with pytest.raises(AnswerProviderError):
            OpenAIAnswerProvider(client).generate("Private question", [])
    else:
        assert rewrite_query(client, "Private question") == "Private question"

    lines = [m for m in caplog.messages if "alert=openai_spend_limit" in m]
    assert len(lines) == int(alert)
    if alert:
        assert f"operation={operation}" in lines[0]
    assert "Private " not in caplog.text


def test_monitor_alerts_on_new_issues_and_recovers_without_repeating(monkeypatch, caplog):
    when = datetime(2026, 1, 1, tzinfo=UTC)
    health = AsyncMock(side_effect=[
        UploadHealth(queued=2, processing=1, failed=1, last_failure=when),
        UploadHealth(queued=2, processing=1, failed=1, last_failure=when),
        UploadHealth(queued=0, processing=0, failed=0, last_failure=None),
    ])
    alive = AsyncMock(side_effect=[True, False, True])
    monkeypatch.setattr("app.workers.monitoring.upload_health", health)
    monkeypatch.setattr("app.workers.monitoring.worker_is_alive", alive)
    conf = Settings(_env_file=None, background_processing_enabled=True)
    monitor = OperationsMonitor(conf)
    factory = MagicMock()
    async def check():
        await monitor.check(factory, now=0)
        await monitor.check(factory, now=15)
        await monitor.check(factory, now=30)

    asyncio.run(check())
    assert sum("alert=stuck_upload " in m for m in caplog.messages) == 1
    assert sum("alert=failed_job " in m for m in caplog.messages) == 1
    assert sum("alert=worker_stopped " in m for m in caplog.messages) == 1
    assert "queued=2 processing=1" in caplog.text
    assert "recovered=stuck_upload" in caplog.text
    assert "recovered=worker_stopped" in caplog.text


def test_monitor_waits_at_start_and_does_not_confuse_redis_outage_with_stopped_worker(monkeypatch, caplog):
    alive = AsyncMock(side_effect=[False, False, RedisConnectionError("private Redis URL"), False, False])
    monkeypatch.setattr("app.workers.monitoring.worker_is_alive", alive)
    monkeypatch.setattr("app.workers.monitoring.upload_health", AsyncMock(return_value=UploadHealth(0, 0, 0, None)))
    monitor = OperationsMonitor(Settings(_env_file=None, background_processing_enabled=True))
    factory = MagicMock()

    async def check():
        for timestamp in (0, 15, 30):
            await monitor.check(factory, now=timestamp)
        assert "alert=worker_stopped " not in caplog.text
        await monitor.check(factory, now=45)
        await monitor.check(factory, now=60)

    asyncio.run(check())
    assert "alert=worker_check_failed" in caplog.text
    assert sum("alert=worker_stopped " in m for m in caplog.messages) == 1
    assert "private Redis URL" not in caplog.text


@pytest.mark.parametrize("scope", ["document", "workspace"])
@pytest.mark.parametrize("elapsed", [1.0, 12.0])
def test_search_route_logs_only_slow_requests(monkeypatch, caplog, scope, elapsed):
    from uuid import UUID

    from app.api.routes import search

    conf = Settings(_env_file=None, local_api_key="test", openai_api_key="test")
    clock = iter([0, elapsed])
    monkeypatch.setattr(search, "perf_counter", lambda: next(clock))
    monkeypatch.setattr(search, "_readable_versions", AsyncMock(return_value=Mock()))
    session_factory = Mock()
    session_factory.begin.return_value.__aenter__ = AsyncMock(return_value=SimpleNamespace(scalar=AsyncMock(
        return_value=SimpleNamespace(id=UUID(int=1), document_id=UUID(int=2), tenant_id=UUID(int=3), search_write_id=None)
    )))
    session_factory.begin.return_value.__aexit__ = AsyncMock()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        settings=conf, database=SimpleNamespace(session_factory=session_factory), vector_store=Mock()
    )))
    retrieval = Mock()
    answer_service = Mock()
    answer_service.answer.return_value = SimpleNamespace(answer=None, citations=[])
    monkeypatch.setattr(search, "build_search_services", lambda *_: (Mock(), retrieval, answer_service))
    monkeypatch.setattr(search, "_workspace_versions", AsyncMock(return_value={}))
    if scope == "document":
        result = asyncio.run(search.search_document(
            search.SearchRequest(document_id=UUID(int=2), query="Private question"), request, "test"
        ))
        assert result.answer is None
    else:
        result = asyncio.run(search.search_workspace(search.WorkspaceSearchRequest(query="Private question"), request, "test"))
        assert result.status == "no_readable_documents"
    messages = [m for m in caplog.messages if "alert=slow_search" in m]
    assert len(messages) == int(elapsed >= 10)
    if messages:
        assert f"scope={scope}" in messages[0]
    assert "Private question" not in caplog.text

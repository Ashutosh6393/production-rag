import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from app.config import Settings
from app.workers.dispatch import dispatch_pending, run_dispatcher


class Factory:
    def __init__(self):
        self.active = False
        self.opened = 0
        self.closed = 0

    @asynccontextmanager
    async def begin(self):
        assert not self.active
        self.active = True
        self.opened += 1
        try:
            yield self
        finally:
            self.active = False
            self.closed += 1


def test_drain_uses_separate_transactions_and_stops_when_empty(monkeypatch):
    factory = Factory()
    send_task = Mock()
    dispatch = AsyncMock(side_effect=[True, True, False])
    monkeypatch.setattr("app.workers.dispatch.dispatch_one", dispatch)

    assert asyncio.run(dispatch_pending(factory, send_task)) == 2
    assert factory.opened == factory.closed == 3
    assert dispatch.await_count == 3
    assert all(call.args == (factory, send_task) for call in dispatch.await_args_list)


def test_drain_stops_and_propagates_send_failure(monkeypatch):
    factory = Factory()
    dispatch = AsyncMock(side_effect=RuntimeError("queue unavailable"))
    monkeypatch.setattr("app.workers.dispatch.dispatch_one", dispatch)

    with pytest.raises(RuntimeError, match="queue unavailable"):
        asyncio.run(dispatch_pending(factory, Mock()))
    assert factory.opened == factory.closed == 1


def test_runner_uses_dedicated_queue_and_closes_resources(monkeypatch):
    database = Mock()
    database.dispose = AsyncMock()
    broker = Mock()
    dispatch = AsyncMock(return_value=2)
    monkeypatch.setattr("app.workers.dispatch.dispatch_pending", dispatch)

    assert asyncio.run(run_dispatcher(database, broker)) == 2
    send_task = dispatch.await_args.args[1]
    send_task("sample")
    broker.send_task.assert_called_once_with("sample", queue="prod_rag_ingestion")
    database.dispose.assert_awaited_once()
    broker.close.assert_called_once()


def test_runner_closes_resources_after_failure(monkeypatch):
    database = Mock()
    database.dispose = AsyncMock()
    broker = Mock()
    dispatch = AsyncMock(side_effect=RuntimeError("queue unavailable"))
    monkeypatch.setattr("app.workers.dispatch.dispatch_pending", dispatch)

    with pytest.raises(RuntimeError, match="queue unavailable"):
        asyncio.run(run_dispatcher(database, broker))
    database.dispose.assert_awaited_once()
    broker.close.assert_called_once()


def test_broker_url_is_secret():
    settings = Settings(_env_file=None, celery_broker_url="redis://:secret@localhost:6379/0")
    assert "secret" not in repr(settings)
    assert settings.celery_broker_url.get_secret_value().startswith("redis://")

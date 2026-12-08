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
        self.scalar = AsyncMock(return_value=None)

    def in_transaction(self):
        return self.active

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
    settings = Settings(_env_file=None, celery_broker_url="redis://:private-password-123@localhost:6379/0")
    assert "private-password-123" not in repr(settings)
    assert settings.celery_broker_url.get_secret_value().startswith("redis://")


def test_watch_checks_again_after_empty_queue(monkeypatch):
    from app.workers.dispatch import watch_pending

    async def scenario():
        stop = asyncio.Event()
        dispatch = AsyncMock(side_effect=[0, 1])

        async def second(*args):
            if dispatch.await_count == 1:
                return 0
            stop.set()
            return 1

        dispatch.side_effect = second
        monkeypatch.setattr("app.workers.dispatch.dispatch_pending", dispatch)
        await asyncio.wait_for(watch_pending(Factory(), Mock(), stop=stop, interval=0.01), timeout=5)
        assert dispatch.await_count == 2

    asyncio.run(scenario())


def test_watch_retries_connection_failure(monkeypatch):
    from kombu.exceptions import OperationalError

    from app.workers.dispatch import watch_pending

    async def scenario():
        stop = asyncio.Event()
        calls = 0

        async def send(*args):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("private connection details")
            stop.set()
            return 0

        monkeypatch.setattr("app.workers.dispatch.dispatch_pending", send)
        await asyncio.wait_for(watch_pending(Factory(), Mock(), stop=stop, interval=0.01), timeout=5)
        assert calls == 2

    asyncio.run(scenario())


def test_watch_does_not_hide_unexpected_errors(monkeypatch):
    from app.workers.dispatch import watch_pending

    monkeypatch.setattr("app.workers.dispatch.dispatch_pending", AsyncMock(side_effect=ValueError("bad message")))
    with pytest.raises(ValueError, match="bad message"):
        asyncio.run(watch_pending(Factory(), Mock(), stop=asyncio.Event(), interval=0.01))


def test_watch_runner_closes_resources_on_cancellation(monkeypatch):
    db = Mock()
    db.session_factory = Factory()
    db.dispose = AsyncMock()
    broker = Mock()
    monkeypatch.setattr("app.workers.dispatch.dispatch_pending", AsyncMock(return_value=0))

    async def scenario():
        task = asyncio.create_task(run_dispatcher(db, broker, watch=True))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    db.dispose.assert_awaited_once()
    broker.close.assert_called_once()


def test_settlement_processes_expired_jobs_in_separate_transactions(monkeypatch):
    from uuid import uuid4

    from app.workers.dispatch import settle_pending

    job_id = uuid4()
    factory = Factory()
    factory.scalar = AsyncMock(side_effect=[job_id, None])
    settle = AsyncMock(return_value=Mock())
    monkeypatch.setattr("app.workers.dispatch.settle_expired_job", settle)
    assert asyncio.run(settle_pending(factory)) == 1
    assert factory.opened == factory.closed == 2
    assert settle.await_args.kwargs["job_id"] == job_id
    sql = str(factory.scalar.await_args_list[0].args[0]).lower()
    assert "lease_expires_at" in sql and "for update" in sql


def test_settlement_is_bounded_per_pass(monkeypatch):
    from uuid import uuid4

    from app.workers.dispatch import settle_pending

    factory = Factory()
    factory.scalar = AsyncMock(side_effect=[uuid4(), uuid4()])
    monkeypatch.setattr("app.workers.dispatch.settle_expired_job", AsyncMock(return_value=Mock()))
    assert asyncio.run(settle_pending(factory, limit=2)) == 2
    assert factory.opened == factory.closed == 2


def test_message_sending_can_be_bounded(monkeypatch):
    factory = Factory()
    dispatch = AsyncMock(side_effect=[True, True, True])
    monkeypatch.setattr("app.workers.dispatch.dispatch_one", dispatch)
    assert asyncio.run(dispatch_pending(factory, Mock(), limit=2)) == 2
    assert dispatch.await_count == 2


def test_watch_settles_expired_work_before_sending(monkeypatch):
    from app.workers.dispatch import watch_pending

    async def scenario():
        stop = asyncio.Event()
        settle = AsyncMock(return_value=1)

        async def send(*args, **kwargs):
            assert settle.await_count == 1
            stop.set()
            return 0

        monkeypatch.setattr("app.workers.dispatch.settle_pending", settle)
        monkeypatch.setattr("app.workers.dispatch.dispatch_pending", send)
        await asyncio.wait_for(watch_pending(Factory(), Mock(), stop=stop, interval=0.01), timeout=5)

    asyncio.run(scenario())


def test_watch_cleans_old_search_writes_without_blocking_delivery(monkeypatch):
    from app.vector_store.exceptions import VectorStoreOperationError
    from app.workers.dispatch import watch_pending

    async def scenario():
        stop = asyncio.Event()
        store = Mock()
        cleanup = AsyncMock(side_effect=VectorStoreOperationError("unavailable"))
        send = AsyncMock(side_effect=lambda *_args, **_kwargs: stop.set() or 0)
        monkeypatch.setattr("app.workers.dispatch.settle_pending", AsyncMock(return_value=0))
        monkeypatch.setattr("app.workers.dispatch.requeue_pending", AsyncMock(return_value=0))
        monkeypatch.setattr("app.workers.dispatch.dispatch_pending", send)
        monkeypatch.setattr("app.workers.dispatch.cleanup_pending", cleanup)
        await asyncio.wait_for(watch_pending(Factory(), Mock(), stop=stop, interval=0.01, search_store=store), timeout=5)
        assert send.await_count == 1
        assert cleanup.await_count == 1

    asyncio.run(scenario())


def test_requeue_runs_in_bounded_separate_transactions(monkeypatch):
    from app.workers.dispatch import requeue_pending

    factory = Factory()
    requeue = AsyncMock(side_effect=[True, True, True])
    monkeypatch.setattr("app.workers.dispatch.requeue_stale_message", requeue)
    assert asyncio.run(requeue_pending(factory, limit=2)) == 2
    assert requeue.await_count == 2
    assert factory.opened == factory.closed == 2


def test_watcher_requeues_before_sending(monkeypatch):
    from app.workers.dispatch import watch_pending

    async def scenario():
        stop = asyncio.Event()
        requeue = AsyncMock(return_value=1)
        monkeypatch.setattr("app.workers.dispatch.requeue_pending", requeue)

        async def send(*args, **kwargs):
            assert requeue.await_count == 1
            stop.set()
            return 0

        monkeypatch.setattr("app.workers.dispatch.dispatch_pending", send)
        await asyncio.wait_for(watch_pending(Factory(), Mock(), stop=stop, interval=0.01), timeout=5)

    asyncio.run(scenario())

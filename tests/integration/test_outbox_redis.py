import asyncio
import json
import os
from functools import partial
from uuid import uuid4

import pytest
import redis
from celery import Celery
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import OutboxEvent, Tenant
from app.workers.outbox import dispatch_one


def test_sends_saved_message_to_redis():
    database_url = os.environ.get("TEST_DATABASE_URL")
    redis_url = os.environ.get("TEST_REDIS_URL")
    if not database_url or not redis_url:
        pytest.skip("Set TEST_DATABASE_URL and TEST_REDIS_URL to disposable test services.")
    queue = f"integration-{uuid4().hex}"
    client = redis.Redis.from_url(redis_url)
    app = Celery("outbox-test", broker=redis_url)

    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Integration test", slug=f"test-{uuid4().hex}")
                session.add(tenant)
                await session.flush()
                message = OutboxEvent(
                    tenant_id=tenant.id,
                    event_type="document.ingestion.requested",
                    payload={"job_id": str(uuid4())},
                )
                session.add(message)
                await session.flush()
                message_id = message.id

            async with factory.begin() as session:
                assert await dispatch_one(session, partial(app.send_task, queue=queue))
            async with factory() as session:
                saved = await session.scalar(select(OutboxEvent).where(OutboxEvent.id == message_id))
                assert saved.published_at is not None
            queued = json.loads(client.lindex(queue, 0))
            assert queued["headers"]["id"] == str(message_id)
            assert queued["headers"]["task"] == "app.workers.process_document"
        finally:
            await engine.dispose()

    try:
        asyncio.run(check())
    finally:
        client.delete(queue)
        client.close()
        app.close()


def test_worker_receives_saved_message(monkeypatch):
    import threading

    from celery.contrib.testing.worker import start_worker

    from app.workers import tasks

    database_url = os.environ.get("TEST_DATABASE_URL")
    redis_url = os.environ.get("TEST_REDIS_URL")
    if not database_url or not redis_url:
        pytest.skip("Set TEST_DATABASE_URL and TEST_REDIS_URL to disposable test services.")
    queue = f"worker-test-{uuid4().hex}"
    client = redis.Redis.from_url(redis_url)
    monkeypatch.setenv("CELERY_BROKER_URL", redis_url)
    monkeypatch.setattr(tasks.celery_app.conf, "broker_url", redis_url)
    received = threading.Event()
    captured = []

    async def run_job(tenant_id, job_id):
        captured.append((tenant_id, job_id))
        received.set()
        return True

    monkeypatch.setattr(tasks, "run_worker_job", run_job)

    async def send():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Integration test", slug=f"test-{uuid4().hex}")
                session.add(tenant)
                await session.flush()
                job_id = uuid4()
                session.add(OutboxEvent(tenant_id=tenant.id, event_type="document.ingestion.requested",
                                        payload={"job_id": str(job_id)}))
                await session.flush()
                tenant_id = tenant.id
            async with factory.begin() as session:
                assert await dispatch_one(session, partial(tasks.celery_app.send_task, queue=queue))
            return tenant_id, job_id
        finally:
            await engine.dispose()

    try:
        with start_worker(tasks.celery_app, pool="solo", queues=[queue], perform_ping_check=False, shutdown_timeout=30):
            expected = asyncio.run(send())
            assert received.wait(60)
            assert captured == [expected]
    finally:
        client.delete(queue)
        client.close()
        tasks.celery_app.close()


def test_watch_sends_a_message_added_after_start():
    from app.workers.dispatch import watch_pending

    database_url = os.environ.get("TEST_DATABASE_URL")
    redis_url = os.environ.get("TEST_REDIS_URL")
    if not database_url or not redis_url:
        pytest.skip("Set TEST_DATABASE_URL and TEST_REDIS_URL to disposable test services.")
    queue = f"watch-test-{uuid4().hex}"
    client = redis.Redis.from_url(redis_url)
    app = Celery("watch-test", broker=redis_url)

    async def check():
        engine = create_async_engine(database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        stop = asyncio.Event()
        watcher = asyncio.create_task(watch_pending(factory, partial(app.send_task, queue=queue), stop=stop, interval=0.05))
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Watch test", slug=f"test-{uuid4().hex}")
                session.add(tenant)
                await session.flush()
                message = OutboxEvent(tenant_id=tenant.id, event_type="document.ingestion.requested",
                                      payload={"job_id": str(uuid4())})
                session.add(message)
                await session.flush()
                message_id = message.id

            async def wait_for_message():
                while True:
                    value = await asyncio.to_thread(client.lindex, queue, 0)
                    if value:
                        return json.loads(value)
                    await asyncio.sleep(0.05)

            queued = await asyncio.wait_for(wait_for_message(), timeout=60)
            assert queued["headers"]["id"] == str(message_id)
        finally:
            stop.set()
            await watcher
            await engine.dispose()

    try:
        asyncio.run(check())
    finally:
        client.delete(queue)
        client.close()
        app.close()


def test_worker_retries_a_temporary_failure(monkeypatch):
    import threading

    from celery.contrib.testing.worker import start_worker

    from app.workers import tasks

    redis_url = os.environ.get("TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("Set TEST_REDIS_URL to a disposable Redis service.")
    queue = f"retry-test-{uuid4().hex}"
    client = redis.Redis.from_url(redis_url)
    monkeypatch.setenv("CELERY_BROKER_URL", redis_url)
    monkeypatch.setattr(tasks.celery_app.conf, "broker_url", redis_url)
    received = threading.Event()
    calls = []
    tenant_id, job_id = uuid4(), uuid4()

    async def run_job(actual_tenant, actual_job):
        calls.append((actual_tenant, actual_job))
        if len(calls) == 1:
            raise RuntimeError("private failure details")
        received.set()
        return True

    monkeypatch.setattr(tasks, "run_worker_job", run_job)
    try:
        with start_worker(tasks.celery_app, pool="solo", queues=[queue], perform_ping_check=False, shutdown_timeout=30):
            tasks.celery_app.send_task("app.workers.process_document", args=[str(tenant_id), str(job_id)], queue=queue)
            assert received.wait(60)
            assert calls == [(tenant_id, job_id), (tenant_id, job_id)]
    finally:
        client.delete(queue)
        client.close()
        tasks.celery_app.close()

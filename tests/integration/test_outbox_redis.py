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

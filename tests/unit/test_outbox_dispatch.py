import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.db.models import OutboxEvent
from app.workers.outbox import dispatch_one


class Session:
    def __init__(self, event=None, active=True):
        self.active = active
        self.scalar = AsyncMock(return_value=event)
        self.flush = AsyncMock()
        self.commit = AsyncMock()

    def in_transaction(self):
        return self.active


def event():
    return OutboxEvent(id=uuid4(), tenant_id=uuid4(), event_type="document.ingestion.requested", payload={"job_id": str(uuid4())})


def test_sender_requires_transaction():
    session = Session(active=False)
    with pytest.raises(ValueError, match="transaction"):
        asyncio.run(dispatch_one(session, Mock()))
    session.scalar.assert_not_awaited()


def test_sender_returns_false_when_no_message_is_waiting():
    session = Session()
    send = Mock()
    assert not asyncio.run(dispatch_one(session, send))
    send.assert_not_called()
    sql = str(session.scalar.await_args.args[0].compile(dialect=postgresql.dialect())).lower()
    assert "published_at is null" in sql and "skip locked" in sql


def test_sender_sends_stable_ids_and_marks_message_only_after_send():
    message = event()
    session = Session(message)

    def send(*args, **kwargs):
        assert message.published_at is None
        assert args == ("app.workers.process_document",)
        assert kwargs == {"args": [str(message.tenant_id), message.payload["job_id"]], "task_id": str(message.id)}

    assert asyncio.run(dispatch_one(session, send))
    assert message.published_at is not None
    session.flush.assert_awaited_once()
    session.commit.assert_not_awaited()


def test_sender_leaves_message_unsent_when_queue_fails():
    message = event()
    session = Session(message)
    send = Mock(side_effect=RuntimeError("queue unavailable"))
    with pytest.raises(RuntimeError, match="queue unavailable"):
        asyncio.run(dispatch_one(session, send))
    assert message.published_at is None
    session.flush.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("kind,payload", [("unknown", {"job_id": str(uuid4())}), ("document.ingestion.requested", {}), ("document.ingestion.requested", {"job_id": "bad"})])
def test_sender_rejects_invalid_messages(kind, payload):
    message = event()
    message.event_type = kind
    message.payload = payload
    send = Mock()
    with pytest.raises(ValueError):
        asyncio.run(dispatch_one(Session(message), send))
    send.assert_not_called()
    assert message.published_at is None

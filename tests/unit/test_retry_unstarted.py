import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.db.jobs import retry_unstarted_job
from app.db.models import IngestionJob, OutboxEvent


def make_session(job=None):
    session = Mock()
    session.in_transaction.return_value = True
    session.scalar = AsyncMock(return_value=job)
    session.flush = AsyncMock()
    return session


def test_retry_adds_message_for_claimed_job():
    job = IngestionJob(id=uuid4(), tenant_id=uuid4(), document_id=uuid4(), document_version_id=uuid4())
    session = make_session(job)
    assert asyncio.run(retry_unstarted_job(session, job_id=job.id, owner="worker")) is job
    event = session.add.call_args.args[0]
    assert isinstance(event, OutboxEvent)
    assert event.tenant_id == job.tenant_id
    assert event.payload == {"job_id": str(job.id)}
    statement = str(session.scalar.await_args.args[0]).lower()
    for term in ("lease_owner", "lease_expires_at", "attempt_count", "max_attempts", "document_versions.status"):
        assert term in statement
    assert "available_at=(clock_timestamp() + make_interval" in statement
    session.flush.assert_awaited_once()


def test_retry_does_not_send_message_when_claim_is_not_eligible():
    session = make_session()
    assert asyncio.run(retry_unstarted_job(session, job_id=uuid4(), owner="worker")) is None
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


def test_retry_requires_transaction():
    session = make_session()
    session.in_transaction.return_value = False
    with pytest.raises(ValueError, match="transaction"):
        asyncio.run(retry_unstarted_job(session, job_id=uuid4(), owner="worker"))

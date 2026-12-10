import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.db.jobs import claim_job
from app.db.models import IngestionJob


class Session:
    def __init__(self, job=None, active=True):
        self.active = active
        self.scalar = AsyncMock(return_value=job)
        self.commit = AsyncMock()

    def in_transaction(self):
        return self.active


def test_claim_requires_transaction():
    session = Session(active=False)
    with pytest.raises(ValueError, match="transaction"):
        asyncio.run(claim_job(session, job_id=uuid4(), owner="worker", lease=timedelta(minutes=1)))
    session.scalar.assert_not_awaited()


@pytest.mark.parametrize("owner,lease", [("", timedelta(minutes=1)), ("  ", timedelta(minutes=1)), ("worker", timedelta(0))])
def test_claim_rejects_invalid_claim(owner, lease):
    session = Session()
    with pytest.raises(ValueError):
        asyncio.run(claim_job(session, job_id=uuid4(), owner=owner, lease=lease))
    session.scalar.assert_not_awaited()


def test_claim_returns_matching_job_without_committing():
    job = IngestionJob(id=uuid4())
    session = Session(job)
    result = asyncio.run(claim_job(session, job_id=job.id, owner="worker", lease=timedelta(minutes=1)))
    assert result is job
    statement = str(session.scalar.await_args.args[0]).lower()
    assert "update ingestion_jobs" in statement
    assert "status" in statement and "available_at" in statement and "attempt_count" in statement
    assert "returning" in statement
    session.commit.assert_not_awaited()


def test_claim_returns_none_when_no_job_can_be_claimed():
    session = Session()
    assert asyncio.run(claim_job(session, job_id=uuid4(), owner="worker", lease=timedelta(minutes=1))) is None
    session.commit.assert_not_awaited()


def test_claim_refuses_jobs_for_archived_documents():
    session = Session()
    asyncio.run(claim_job(session, job_id=uuid4(), owner="worker", lease=timedelta(minutes=1)))
    statement = str(session.scalar.await_args.args[0]).lower()
    assert "documents.archived_at is null" in statement


def test_claim_propagates_database_errors():
    session = Session()
    session.scalar.side_effect = RuntimeError("database unavailable")
    with pytest.raises(RuntimeError, match="database unavailable"):
        asyncio.run(claim_job(session, job_id=uuid4(), owner="worker", lease=timedelta(minutes=1)))

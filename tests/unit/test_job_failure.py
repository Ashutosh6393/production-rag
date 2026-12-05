import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.db.jobs import fail_job
from app.db.models import IngestionJob


class Session:
    def __init__(self, result=None, active=True):
        self.active = active
        self.scalar = AsyncMock(return_value=result)
        self.commit = AsyncMock()

    def in_transaction(self):
        return self.active


def test_failure_requires_transaction():
    session = Session(active=False)
    with pytest.raises(ValueError, match="transaction"):
        asyncio.run(fail_job(session, job_id=uuid4(), owner="worker", error_code="PROCESSING_FAILED"))
    session.scalar.assert_not_awaited()


@pytest.mark.parametrize("owner,code", [("", "ERROR"), ("worker", ""), ("worker", "  "), ("worker", "x" * 101)])
def test_failure_rejects_invalid_inputs(owner, code):
    session = Session()
    with pytest.raises(ValueError):
        asyncio.run(fail_job(session, job_id=uuid4(), owner=owner, error_code=code))
    session.scalar.assert_not_awaited()


def test_failure_returns_updated_job_without_committing():
    job = IngestionJob(id=uuid4())
    session = Session(job)
    assert asyncio.run(fail_job(session, job_id=job.id, owner="worker", error_code="PROCESSING_FAILED")) is job
    sql = str(session.scalar.await_args.args[0]).lower()
    assert "document_versions" in sql and "lease_owner" in sql and "lease_expires_at" in sql
    session.commit.assert_not_awaited()


def test_failure_returns_none_when_conditions_are_not_met():
    session = Session()
    assert asyncio.run(fail_job(session, job_id=uuid4(), owner="worker", error_code="PROCESSING_FAILED")) is None


def test_failure_propagates_database_errors():
    session = Session()
    session.scalar.side_effect = RuntimeError("database failure")
    with pytest.raises(RuntimeError, match="database failure"):
        asyncio.run(fail_job(session, job_id=uuid4(), owner="worker", error_code="PROCESSING_FAILED"))

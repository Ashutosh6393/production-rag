import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.db.jobs import renew_job_claim
from app.db.models import IngestionJob


class Session:
    def __init__(self, result=None, active=True):
        self.active = active
        self.scalar = AsyncMock(return_value=result)
        self.commit = AsyncMock()

    def in_transaction(self):
        return self.active


def test_renew_requires_transaction():
    session = Session(active=False)
    with pytest.raises(ValueError, match="transaction"):
        asyncio.run(renew_job_claim(session, job_id=uuid4(), owner="worker", lease=timedelta(minutes=1)))
    session.scalar.assert_not_awaited()


@pytest.mark.parametrize("owner,lease", [("", timedelta(minutes=1)), ("  ", timedelta(minutes=1)), ("worker", timedelta(0))])
def test_renew_rejects_invalid_inputs(owner, lease):
    session = Session()
    with pytest.raises(ValueError):
        asyncio.run(renew_job_claim(session, job_id=uuid4(), owner=owner, lease=lease))
    session.scalar.assert_not_awaited()


def test_renew_returns_job_without_committing():
    job = IngestionJob(id=uuid4())
    session = Session(job)
    result = asyncio.run(renew_job_claim(session, job_id=job.id, owner="worker", lease=timedelta(minutes=1)))
    assert result is job
    statement = str(session.scalar.await_args.args[0]).lower()
    assert "lease_owner" in statement and "lease_expires_at" in statement and "status" in statement
    session.commit.assert_not_awaited()


def test_renew_returns_none_when_claim_is_not_owned_or_has_expired():
    session = Session()
    assert asyncio.run(renew_job_claim(session, job_id=uuid4(), owner="worker", lease=timedelta(minutes=1))) is None

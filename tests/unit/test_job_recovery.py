import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.db.jobs import settle_expired_job
from app.db.models import Document, DocumentVersion, DocumentVersionStatus, IngestionJob, IngestionJobStatus


class Session:
    def __init__(self, row=None, active=True):
        self.active = active
        result = Mock()
        result.one_or_none.return_value = row
        self.execute = AsyncMock(return_value=result)
        self.add = Mock()
        self.flush = AsyncMock()
        self.commit = AsyncMock()

    def in_transaction(self):
        return self.active


def make_row(status, *, published=False):
    tenant_id, document_id, version_id, job_id = uuid4(), uuid4(), uuid4(), uuid4()
    job = IngestionJob(id=job_id, tenant_id=tenant_id, document_id=document_id, document_version_id=version_id,
                       status=IngestionJobStatus.RUNNING, lease_owner="old", attempt_count=3, max_attempts=3)
    version = DocumentVersion(id=version_id, tenant_id=tenant_id, document_id=document_id, status=status)
    document = Document(id=document_id, tenant_id=tenant_id, published_version_id=version_id if published else None)
    return job, version, document


def test_recovery_requires_transaction():
    session = Session(active=False)
    with pytest.raises(ValueError, match="transaction"):
        asyncio.run(settle_expired_job(session, job_id=uuid4()))
    session.execute.assert_not_awaited()


def test_recovery_ignores_missing_or_unexpired_job():
    session = Session()
    assert asyncio.run(settle_expired_job(session, job_id=uuid4())) is None
    assert "for update" in str(session.execute.await_args.args[0]).lower()
    session.flush.assert_not_awaited()


def test_recovery_records_published_version_as_success():
    job, version, doc = make_row(DocumentVersionStatus.READY, published=True)
    session = Session((job, version, doc))
    assert asyncio.run(settle_expired_job(session, job_id=job.id)) is job
    assert job.status is IngestionJobStatus.SUCCEEDED
    assert version.status is DocumentVersionStatus.READY
    assert job.lease_owner is None and job.lease_expires_at is None and job.completed_at is not None
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("status", [DocumentVersionStatus.UPLOADING, DocumentVersionStatus.QUEUED,
                                    DocumentVersionStatus.PROCESSING, DocumentVersionStatus.INDEXING,
                                    DocumentVersionStatus.FAILED, DocumentVersionStatus.READY])
def test_recovery_marks_unfinished_job_failed(status):
    job, version, doc = make_row(status)
    session = Session((job, version, doc))
    asyncio.run(settle_expired_job(session, job_id=job.id))
    assert job.status is IngestionJobStatus.FAILED
    assert version.status is (DocumentVersionStatus.READY if status is DocumentVersionStatus.READY else DocumentVersionStatus.FAILED)
    assert job.last_error_code == "WORKER_LOST"
    assert job.lease_owner is None and job.lease_expires_at is None


def test_recovery_preserves_cancellation():
    job, version, doc = make_row(DocumentVersionStatus.CANCELLED)
    asyncio.run(settle_expired_job(Session((job, version, doc)), job_id=job.id))
    assert job.status is IngestionJobStatus.CANCELLED
    assert version.status is DocumentVersionStatus.CANCELLED


def test_recovery_requeues_unfinished_job_with_attempts_left():
    job, version, doc = make_row(DocumentVersionStatus.INDEXING)
    job.attempt_count = 1
    job.max_attempts = 3
    session = Session((job, version, doc))
    asyncio.run(settle_expired_job(session, job_id=job.id))
    assert job.status is IngestionJobStatus.PENDING
    assert version.status is DocumentVersionStatus.QUEUED
    assert job.lease_owner is None and job.lease_expires_at is None
    assert job.last_error_code == "WORKER_LOST"
    assert session.add.call_count == 1

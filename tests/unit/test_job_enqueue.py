import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.db.jobs import enqueue_document
from app.db.models import DocumentVersion, DocumentVersionStatus, IngestionJob, OutboxEvent


class Session:
    def __init__(self, version=None, active=True):
        self.version = version
        self.active = active
        self.added = []
        self.flush = AsyncMock()
        self.commit = AsyncMock()
        self.scalar = AsyncMock(side_effect=[version, None])

    def in_transaction(self):
        return self.active

    def add(self, value):
        self.added.append(value)


def test_enqueue_requires_transaction():
    session = Session(active=False)
    with pytest.raises(ValueError, match="transaction"):
        asyncio.run(enqueue_document(session, tenant_id=uuid4(), document_id=uuid4(), version_id=uuid4()))
    assert not session.added


def test_enqueue_rejects_missing_or_wrong_tenant_version():
    session = Session()
    with pytest.raises(ValueError, match="queued"):
        asyncio.run(enqueue_document(session, tenant_id=uuid4(), document_id=uuid4(), version_id=uuid4()))
    assert not session.added
    sql = str(session.scalar.await_args.args[0])
    assert "tenant_id" in sql and "document_id" in sql and "id" in sql


def test_enqueue_rejects_version_that_is_not_queued():
    session = Session(DocumentVersion(status=DocumentVersionStatus.READY))
    with pytest.raises(ValueError, match="queued"):
        asyncio.run(enqueue_document(session, tenant_id=uuid4(), document_id=uuid4(), version_id=uuid4()))
    assert not session.added


def test_enqueue_creates_job_and_matching_message_without_committing():
    tenant_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    session = Session(DocumentVersion(status=DocumentVersionStatus.QUEUED))
    job = asyncio.run(enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version_id))
    assert isinstance(job, IngestionJob)
    assert job.tenant_id == tenant_id and job.document_id == document_id and job.document_version_id == version_id
    event = next(item for item in session.added if isinstance(item, OutboxEvent))
    assert event.tenant_id == tenant_id
    assert event.event_type == "document.ingestion.requested"
    assert event.payload == {"job_id": str(job.id)}
    session.commit.assert_not_awaited()


def test_enqueue_propagates_database_failure():
    session = Session(DocumentVersion(status=DocumentVersionStatus.QUEUED))
    session.flush.side_effect = RuntimeError("database failure")
    with pytest.raises(RuntimeError, match="database failure"):
        asyncio.run(enqueue_document(session, tenant_id=uuid4(), document_id=uuid4(), version_id=uuid4()))
    session.commit.assert_not_awaited()



def test_enqueue_reuses_existing_job_without_creating_another_message():
    tenant_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    session = Session(DocumentVersion(status=DocumentVersionStatus.QUEUED))
    existing = IngestionJob(id=uuid4(), tenant_id=tenant_id, document_id=document_id, document_version_id=version_id)
    session.scalar.side_effect = [session.version, existing]
    result = asyncio.run(enqueue_document(session, tenant_id=tenant_id, document_id=document_id, version_id=version_id))
    assert result is existing
    assert not session.added
    session.commit.assert_not_awaited()


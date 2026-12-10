import asyncio
from types import SimpleNamespace
from uuid import uuid4

from app.db.jobs import cancel_pending_document_jobs
from app.db.models import DocumentVersion, DocumentVersionStatus, IngestionJob, IngestionJobStatus


class Session:
    def __init__(self, rows):
        self.rows = rows
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return SimpleNamespace(all=lambda: self.rows)

    def in_transaction(self):
        return True

    async def flush(self):
        pass


def test_archive_cancels_waiting_jobs_and_queued_versions():
    tenant_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    job = IngestionJob(id=uuid4(), tenant_id=tenant_id, document_id=document_id,
                       document_version_id=version_id, status=IngestionJobStatus.PENDING)
    version = DocumentVersion(id=version_id, tenant_id=tenant_id, document_id=document_id,
                              version_number=1, status=DocumentVersionStatus.QUEUED)
    session = Session([(job, version)])

    assert asyncio.run(cancel_pending_document_jobs(session, tenant_id=tenant_id, document_id=document_id)) == 1
    assert job.status is IngestionJobStatus.CANCELLED
    assert job.completed_at is not None
    assert version.status is DocumentVersionStatus.CANCELLED
    sql = str(session.statements[0].compile(compile_kwargs={"literal_binds": True})).lower()
    assert "ingestion_jobs.status" in sql and "pending" in sql


def test_cancel_pending_jobs_requires_transaction():
    session = Session([])
    session.in_transaction = lambda: False
    try:
        asyncio.run(cancel_pending_document_jobs(session, tenant_id=uuid4(), document_id=uuid4()))
    except ValueError as error:
        assert "transaction" in str(error)
    else:
        raise AssertionError("expected a transaction error")

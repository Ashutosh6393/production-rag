import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.db.models import DocumentVersion, IngestionJob
from app.workers.processing import process_job


class Session:
    def __init__(self, row):
        result = Mock()
        result.one_or_none.return_value = row
        self.execute = AsyncMock(return_value=result)


class Database:
    def __init__(self, row):
        self.session = Session(row)
        self.session_factory = self

    @asynccontextmanager
    async def begin(self):
        yield self.session


def make_row():
    tenant_id, document_id, version_id, job_id = uuid4(), uuid4(), uuid4(), uuid4()
    job = IngestionJob(id=job_id, tenant_id=tenant_id, document_id=document_id, document_version_id=version_id)
    version = DocumentVersion(id=version_id, tenant_id=tenant_id, document_id=document_id,
                              source_object_key="a" * 32 + ".pdf", original_filename="report.pdf")
    return job, version


def setup(monkeypatch, row):
    db = Database(row)
    processor = Mock()
    processor.process_version = AsyncMock()
    claim = AsyncMock(return_value=row[0] if row else None)
    complete = AsyncMock(return_value=row[0] if row else None)
    fail = AsyncMock(return_value=row[0] if row else None)
    monkeypatch.setattr("app.workers.processing.claim_job", claim)
    monkeypatch.setattr("app.workers.processing.complete_job", complete)
    monkeypatch.setattr("app.workers.processing.fail_job", fail)
    return db, processor, claim, complete, fail


def test_missing_or_wrong_tenant_job_is_not_processed(monkeypatch, tmp_path):
    db, processor, claim, _, _ = setup(monkeypatch, None)
    assert not asyncio.run(process_job(db, processor, tmp_path, tenant_id=uuid4(), job_id=uuid4()))
    claim.assert_not_awaited()
    processor.process_version.assert_not_awaited()
    sql = str(db.session.execute.await_args.args[0]).lower()
    assert "ingestion_jobs.tenant_id" in sql and "ingestion_jobs.id" in sql


def test_repeated_message_does_not_process_claimed_job(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, claim, _, _ = setup(monkeypatch, (job, version))
    claim.return_value = None
    assert not asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    processor.process_version.assert_not_awaited()


def test_rejects_source_outside_upload_directory(monkeypatch, tmp_path):
    job, version = make_row()
    version.source_object_key = "../outside.pdf"
    db, processor, claim, _, _ = setup(monkeypatch, (job, version))
    with pytest.raises(ValueError, match="source"):
        asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    claim.assert_not_awaited()
    processor.process_version.assert_not_awaited()


def test_processes_claimed_job_and_records_success(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, claim, complete, _ = setup(monkeypatch, (job, version))
    assert asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    processor.process_version.assert_awaited_once_with(
        tenant_id=job.tenant_id, document_id=job.document_id, version_id=version.id,
        source_path=Path(tmp_path).resolve() / version.source_object_key, source_name="report.pdf",
    )
    assert claim.await_args.kwargs["owner"] == complete.await_args.kwargs["owner"]
    assert claim.await_args.kwargs["owner"]


def test_processing_failure_records_safe_error_and_propagates(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, _, complete, fail = setup(monkeypatch, (job, version))
    processor.process_version.side_effect = RuntimeError("secret content")
    with pytest.raises(RuntimeError, match="secret content"):
        asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    assert fail.await_args.kwargs["error_code"] == "PROCESSING_FAILED"
    complete.assert_not_awaited()


def test_expired_claim_does_not_mark_success(monkeypatch, tmp_path):
    job, version = make_row()
    db, _, _, complete, _ = setup(monkeypatch, (job, version))
    complete.return_value = None
    with pytest.raises(RuntimeError, match="claim"):
        asyncio.run(process_job(db, Mock(process_version=AsyncMock()), tmp_path, tenant_id=job.tenant_id, job_id=job.id))

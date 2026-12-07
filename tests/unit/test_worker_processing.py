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
    monkeypatch.setattr("app.workers.processing.retry_unstarted_job", AsyncMock(return_value=None), raising=False)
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
        claim_job_id=job.id, claim_owner=claim.await_args.kwargs["owner"],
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


def test_processing_failure_does_not_retry_after_processor_started(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, _, _, fail = setup(monkeypatch, (job, version))
    retry = AsyncMock(return_value=job)
    monkeypatch.setattr("app.workers.processing.retry_unstarted_job", retry)
    processor.process_version.side_effect = RuntimeError("processing failed")
    with pytest.raises(RuntimeError, match="processing failed"):
        asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    retry.assert_not_awaited()
    fail.assert_awaited_once()


def test_expired_claim_does_not_mark_success(monkeypatch, tmp_path):
    job, version = make_row()
    db, _, _, complete, _ = setup(monkeypatch, (job, version))
    complete.return_value = None
    with pytest.raises(RuntimeError, match="claim"):
        asyncio.run(process_job(db, Mock(process_version=AsyncMock()), tmp_path, tenant_id=job.tenant_id, job_id=job.id))


def test_long_processing_renews_claim(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, claim, complete, _ = setup(monkeypatch, (job, version))
    renewed = asyncio.Event()

    async def renew(*args, **kwargs):
        renewed.set()
        return job

    async def process(**kwargs):
        await asyncio.wait_for(renewed.wait(), timeout=5)

    renew_mock = AsyncMock(side_effect=renew)
    processor.process_version.side_effect = process
    monkeypatch.setattr("app.workers.processing.renew_job_claim", renew_mock)
    monkeypatch.setattr("app.workers.processing._RENEW_INTERVAL_SECONDS", 0.01)
    assert asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    assert renew_mock.await_count >= 1
    assert renew_mock.await_args.kwargs["owner"] == claim.await_args.kwargs["owner"]
    complete.assert_awaited_once()


@pytest.mark.parametrize("failure", [None, RuntimeError("database unavailable")])
def test_renewal_failure_prevents_success(monkeypatch, tmp_path, failure):
    job, version = make_row()
    db, processor, _, complete, _ = setup(monkeypatch, (job, version))
    attempted = asyncio.Event()

    async def renew(*args, **kwargs):
        attempted.set()
        if failure is not None:
            raise failure

    async def process(**kwargs):
        await asyncio.wait_for(attempted.wait(), timeout=5)

    processor.process_version.side_effect = process
    monkeypatch.setattr("app.workers.processing.renew_job_claim", AsyncMock(side_effect=renew))
    monkeypatch.setattr("app.workers.processing._RENEW_INTERVAL_SECONDS", 0.01)
    with pytest.raises(RuntimeError, match="claim"):
        asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    complete.assert_not_awaited()


def test_processing_error_stops_renewal(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, _, complete, fail = setup(monkeypatch, (job, version))
    processor.process_version.side_effect = RuntimeError("processing failed")
    renew = AsyncMock(return_value=job)
    monkeypatch.setattr("app.workers.processing.renew_job_claim", renew)
    with pytest.raises(RuntimeError, match="processing failed"):
        asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    fail.assert_awaited_once()
    complete.assert_not_awaited()
    renew.assert_not_awaited()


def test_cancellation_stops_renewal(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, _, complete, _ = setup(monkeypatch, (job, version))
    renew = AsyncMock(return_value=job)
    monkeypatch.setattr("app.workers.processing.renew_job_claim", renew)
    monkeypatch.setattr("app.workers.processing._RENEW_INTERVAL_SECONDS", 0.01)

    async def scenario():
        started = asyncio.Event()

        async def process(**kwargs):
            started.set()
            await asyncio.Event().wait()

        processor.process_version.side_effect = process
        task = asyncio.create_task(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        count = renew.await_count
        await asyncio.sleep(0.04)
        assert renew.await_count == count

    asyncio.run(scenario())
    complete.assert_not_awaited()


def test_worker_passes_claim_to_processor(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, claim, _, _ = setup(monkeypatch, (job, version))
    assert asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    assert processor.process_version.await_args.kwargs["claim_job_id"] == job.id
    assert processor.process_version.await_args.kwargs["claim_owner"] == claim.await_args.kwargs["owner"]


def test_s3_job_uses_temporary_copy(monkeypatch, tmp_path):
    job, version = make_row()
    key = version.source_object_key
    version.source_object_key = f"s3://private-documents/{key}"
    db, processor, _, complete, _ = setup(monkeypatch, (job, version))
    storage = Mock()
    storage.key_from_reference.return_value = key
    temporary = tmp_path / "temporary.pdf"

    async def materialize(actual_key, process):
        assert actual_key == key
        return await process(temporary)

    storage.process_materialized = AsyncMock(side_effect=materialize)
    assert asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id, s3_storage=storage))
    assert processor.process_version.await_args.kwargs["source_path"] == temporary
    complete.assert_awaited_once()


def test_s3_job_requires_matching_storage(monkeypatch, tmp_path):
    job, version = make_row()
    version.source_object_key = f"s3://private-documents/{version.source_object_key}"
    db, processor, claim, _, _ = setup(monkeypatch, (job, version))
    with pytest.raises(ValueError, match="storage"):
        asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id))
    claim.assert_not_awaited()
    processor.process_version.assert_not_awaited()


def test_s3_download_failure_marks_job_failed(monkeypatch, tmp_path):
    job, version = make_row()
    version.source_object_key = f"s3://private-documents/{version.source_object_key}"
    db, processor, _, complete, fail = setup(monkeypatch, (job, version))
    storage = Mock()
    storage.key_from_reference.return_value = "a" * 32 + ".pdf"
    storage.process_materialized = AsyncMock(side_effect=RuntimeError("private storage details"))
    guard = AsyncMock()
    transition = AsyncMock()
    monkeypatch.setattr("app.workers.processing._check_claim", guard, raising=False)
    monkeypatch.setattr("app.workers.processing.DocumentLifecycleService.transition_version", transition, raising=False)
    with pytest.raises(RuntimeError, match="private storage details"):
        asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id, s3_storage=storage))
    guard.assert_awaited_once()
    assert transition.await_args.kwargs["target_status"].value == "FAILED"
    assert fail.await_args.kwargs["error_code"] == "PROCESSING_FAILED"
    complete.assert_not_awaited()


def test_s3_download_failure_requeues_unstarted_job(monkeypatch, tmp_path):
    job, version = make_row()
    version.source_object_key = f"s3://private-documents/{version.source_object_key}"
    db, processor, claim, complete, fail = setup(monkeypatch, (job, version))
    storage = Mock()
    storage.key_from_reference.return_value = "a" * 32 + ".pdf"
    storage.process_materialized = AsyncMock(side_effect=RuntimeError("private storage details"))
    retry = AsyncMock(return_value=job)
    monkeypatch.setattr("app.workers.processing.retry_unstarted_job", retry, raising=False)
    with pytest.raises(RuntimeError, match="private storage details"):
        asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id, s3_storage=storage))
    assert retry.await_args.kwargs == {"job_id": job.id, "owner": claim.await_args.kwargs["owner"]}
    processor.process_version.assert_not_awaited()
    fail.assert_not_awaited()
    complete.assert_not_awaited()


def test_local_job_still_works_when_s3_is_configured(monkeypatch, tmp_path):
    job, version = make_row()
    db, processor, _, _, _ = setup(monkeypatch, (job, version))
    storage = Mock()
    assert asyncio.run(process_job(db, processor, tmp_path, tenant_id=job.tenant_id, job_id=job.id, s3_storage=storage))
    storage.process_materialized.assert_not_called()
    assert processor.process_version.await_args.kwargs["source_path"] == tmp_path.resolve() / version.source_object_key

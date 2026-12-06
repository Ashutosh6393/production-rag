import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.config import Settings
from app.workers.tasks import celery_app, process_document, run_worker_job


def test_queue_task_has_expected_name():
    assert process_document.name == "app.workers.process_document"
    assert celery_app.tasks[process_document.name] is process_document._get_current_object()


def test_queue_task_rejects_invalid_ids():
    with pytest.raises(ValueError, match="identifier"):
        process_document.run("bad", str(uuid4()))


def test_queue_task_runs_job_with_valid_ids(monkeypatch):
    tenant_id, job_id = uuid4(), uuid4()
    run = AsyncMock(return_value=True)
    monkeypatch.setattr("app.workers.tasks.run_worker_job", run)
    assert process_document.run(str(tenant_id), str(job_id)) is True
    assert run.await_args.args == (tenant_id, job_id)


def test_queue_task_hides_processing_error(monkeypatch):
    run = AsyncMock(side_effect=RuntimeError("private document contents"))
    monkeypatch.setattr("app.workers.tasks.run_worker_job", run)
    with pytest.raises(RuntimeError, match="processing failed") as exc:
        process_document.run(str(uuid4()), str(uuid4()))
    assert "private document contents" not in str(exc.value)


def setup_services(monkeypatch, tmp_path):
    settings = Settings(_env_file=None, local_upload_directory=tmp_path)
    monkeypatch.setattr("app.workers.tasks.get_settings", lambda: settings)
    db = Mock()
    db.dispose = AsyncMock()
    qdrant = Mock()
    monkeypatch.setattr("app.workers.tasks.Database", Mock(return_value=db))
    monkeypatch.setattr("app.workers.tasks.QdrantClientManager", Mock(return_value=qdrant))
    monkeypatch.setattr("app.workers.tasks.QdrantCollectionManager", Mock())
    monkeypatch.setattr("app.workers.tasks.QdrantVectorStore", Mock())
    monkeypatch.setattr("app.workers.tasks.IndexingService", Mock())
    monkeypatch.setattr("app.workers.tasks.DocumentProcessingService", Mock())
    process = AsyncMock(return_value=True)
    monkeypatch.setattr("app.workers.tasks.process_job", process)
    return db, qdrant, process


def test_worker_calls_processor_and_closes_connections(monkeypatch, tmp_path):
    db, qdrant, process = setup_services(monkeypatch, tmp_path)
    tenant_id, job_id = uuid4(), uuid4()
    assert asyncio.run(run_worker_job(tenant_id, job_id)) is True
    assert process.await_args.args[0] is db
    assert process.await_args.args[2] == tmp_path
    assert process.await_args.kwargs == {"tenant_id": tenant_id, "job_id": job_id, "s3_storage": None}
    db.dispose.assert_awaited_once()
    qdrant.close.assert_called_once()


def test_worker_closes_connections_after_processing_failure(monkeypatch, tmp_path):
    db, qdrant, process = setup_services(monkeypatch, tmp_path)
    process.side_effect = RuntimeError("failed")
    with pytest.raises(RuntimeError, match="failed"):
        asyncio.run(run_worker_job(uuid4(), uuid4()))
    db.dispose.assert_awaited_once()
    qdrant.close.assert_called_once()


def test_worker_closes_database_when_search_setup_fails(monkeypatch, tmp_path):
    db, _, _ = setup_services(monkeypatch, tmp_path)
    monkeypatch.setattr("app.workers.tasks.QdrantClientManager", Mock(side_effect=RuntimeError("failed")))
    with pytest.raises(RuntimeError, match="failed"):
        asyncio.run(run_worker_job(uuid4(), uuid4()))
    db.dispose.assert_awaited_once()


def test_queue_task_retries_sanitized_failure(monkeypatch):
    from celery.exceptions import Retry

    run = AsyncMock(side_effect=RuntimeError("private document contents"))
    retry = Mock(side_effect=Retry())
    monkeypatch.setattr("app.workers.tasks.run_worker_job", run)
    task = process_document._get_current_object()
    monkeypatch.setattr(task, "retry", retry)
    task.push_request(retries=2, called_directly=False)
    try:
        with pytest.raises(Retry):
            process_document.run(str(uuid4()), str(uuid4()))
    finally:
        task.pop_request()
    assert retry.call_count == 1
    assert retry.call_args.kwargs["countdown"] == 4
    assert retry.call_args.kwargs["max_retries"] == 5
    assert "private" not in str(retry.call_args.kwargs["exc"])


def test_queue_task_does_not_retry_invalid_ids(monkeypatch):
    retry = Mock()
    task = process_document._get_current_object()
    monkeypatch.setattr(task, "retry", retry)
    with pytest.raises(ValueError, match="identifier"):
        process_document.run("bad", str(uuid4()))
    retry.assert_not_called()


@pytest.mark.parametrize("fail", [False, True])
def test_worker_closes_s3_client_after_job(monkeypatch, tmp_path, fail):
    db, qdrant, process = setup_services(monkeypatch, tmp_path)
    storage = Mock()
    monkeypatch.setattr("app.workers.tasks.create_s3_storage", Mock(return_value=storage))
    if fail:
        process.side_effect = RuntimeError("failed")
        with pytest.raises(RuntimeError, match="failed"):
            asyncio.run(run_worker_job(uuid4(), uuid4()))
    else:
        assert asyncio.run(run_worker_job(uuid4(), uuid4()))
    assert process.await_args.kwargs["s3_storage"] is storage
    storage.close.assert_called_once()
    db.dispose.assert_awaited_once()
    qdrant.close.assert_called_once()

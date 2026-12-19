import asyncio
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from redis import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db.models import Document, DocumentVersion, DocumentVersionStatus, IngestionJob, IngestionJobStatus, Tenant
from app.workers.monitoring import WORKER_HEARTBEAT_KEY, OperationsMonitor, UploadHealth, upload_health


def test_upload_health_counts_only_stuck_or_recent_failed_work(caplog):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        now = datetime.now(UTC)
        tenant = Tenant(id=uuid4(), name="Monitoring fixture", slug=uuid4().hex)
        try:
            async with factory() as session:
                session.add(tenant)
                await session.flush()

                async def version(age, status, *, archived=False):
                    doc = Document(id=uuid4(), tenant_id=tenant.id, title="Test upload", archived_at=now if archived else None)
                    session.add(doc)
                    await session.flush()
                    item = DocumentVersion(
                        id=uuid4(), tenant_id=tenant.id, document_id=doc.id, version_number=1, status=status,
                        updated_at=now - timedelta(seconds=age), size_bytes=1, original_filename="test.txt",
                        media_type="text/plain", source_object_key=uuid4().hex, content_sha256="a" * 64,
                    )
                    session.add(item)
                    await session.flush()
                    return item

                async def job(status, *, available_in=0, started_ago=None, lease_for=None, failed_ago=None, archived=False):
                    version_status = {
                        IngestionJobStatus.PENDING: DocumentVersionStatus.QUEUED,
                        IngestionJobStatus.RUNNING: DocumentVersionStatus.PROCESSING,
                        IngestionJobStatus.FAILED: DocumentVersionStatus.FAILED,
                    }[status]
                    item = await version(120, version_status, archived=archived)
                    session.add(IngestionJob(
                        tenant_id=tenant.id, document_id=item.document_id, document_version_id=item.id, status=status,
                        available_at=now + timedelta(seconds=available_in),
                        started_at=now - timedelta(seconds=started_ago) if started_ago is not None else None,
                        lease_expires_at=now + timedelta(seconds=lease_for) if lease_for is not None else None,
                        lease_owner="fixture" if lease_for is not None else None,
                        completed_at=now - timedelta(seconds=failed_ago) if failed_ago is not None else None,
                        attempt_count=0 if status == IngestionJobStatus.PENDING else 1,
                    ))

                await job(IngestionJobStatus.PENDING, available_in=-120)
                await job(IngestionJobStatus.PENDING, available_in=120)
                await job(IngestionJobStatus.PENDING, available_in=-120, archived=True)
                await job(IngestionJobStatus.RUNNING, started_ago=10, lease_for=-1)
                await job(IngestionJobStatus.RUNNING, started_ago=20, lease_for=30)
                await job(IngestionJobStatus.FAILED, failed_ago=2)
                await job(IngestionJobStatus.FAILED, failed_ago=600)
                await version(120, DocumentVersionStatus.UPLOADING)
                await version(5, DocumentVersionStatus.PROCESSING)
                await session.flush()
                assert await upload_health(session, stuck_seconds=60, now=now) == UploadHealth(
                    queued=1, processing=2, failed=1, last_failure=now - timedelta(seconds=2)
                )

                @asynccontextmanager
                async def use_fixture_session():
                    yield session

                monitor = OperationsMonitor(Settings(_env_file=None, monitor_stuck_upload_seconds=60))
                await monitor.check(use_fixture_session)
                assert "alert=stuck_upload queued=1 processing=2" in caplog.text
                assert "alert=failed_job recent_count=1" in caplog.text
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_real_worker_signal_appears_and_expires_after_stop(tmp_path, monkeypatch, caplog):
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_REDIS_URL to a disposable Redis service.")
    env = os.environ | {"CELERY_BROKER_URL": url, "MONITOR_WORKER_HEARTBEAT_SECONDS": "1"}
    monkeypatch.setattr("app.workers.monitoring.upload_health", AsyncMock(return_value=UploadHealth(0, 0, 0, None)))
    monitor = OperationsMonitor(Settings(
        _env_file=None, background_processing_enabled=True, celery_broker_url=url, monitor_worker_heartbeat_seconds=1,
    ))
    with Redis.from_url(url) as redis, (tmp_path / "worker.log").open("w+", encoding="utf8") as log:
        worker = subprocess.Popen([
            sys.executable, "-m", "celery", "-A", "app.workers.tasks:celery_app", "worker",
            "-P", "solo", "-Q", "prod_rag_ingestion", "--without-gossip", "--without-mingle", "--loglevel", "WARNING",
        ], env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 20
            while worker.poll() is None and redis.ttl(WORKER_HEARTBEAT_KEY) not in (1, 2, 3):
                assert time.monotonic() < deadline, "Worker did not write a heartbeat"
                time.sleep(0.15)
            assert worker.poll() is None and redis.exists(WORKER_HEARTBEAT_KEY)
            asyncio.run(monitor.check(MagicMock(), now=0))
            assert "alert=worker_stopped" not in caplog.text
        finally:
            worker.terminate()
            worker.wait(timeout=10)
        deadline = time.monotonic() + 5
        while redis.exists(WORKER_HEARTBEAT_KEY):
            assert time.monotonic() < deadline, "Stopped worker heartbeat did not expire"
            time.sleep(0.15)
        asyncio.run(monitor.check(MagicMock(), now=15))
        assert "alert=worker_stopped heartbeat_expiry_seconds=3" in caplog.text

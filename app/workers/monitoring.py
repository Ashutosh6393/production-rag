"""Report upload and worker health from the existing sender process."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic

from redis import Redis
from redis import asyncio as async_redis
from redis.exceptions import RedisError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import Document, DocumentVersion, DocumentVersionStatus, IngestionJob, IngestionJobStatus

logger = logging.getLogger("app.monitoring")
WORKER_HEARTBEAT_KEY = "prod_rag_ingestion:monitor:heartbeat"
_CHECK_SECONDS = 15
_FAILURE_WINDOW_SECONDS = 300


@dataclass(frozen=True)
class UploadHealth:
    queued: int
    processing: int
    failed: int
    last_failure: datetime | None


async def upload_health(session: AsyncSession, *, stuck_seconds: int, now: datetime) -> UploadHealth:
    cutoff = now - timedelta(seconds=stuck_seconds)
    active_jobs = (select(func.count()).select_from(IngestionJob)
                   .join(Document, Document.id == IngestionJob.document_id)
                   .where(Document.archived_at.is_(None)))
    queued = await session.scalar(active_jobs.where(
        IngestionJob.status == IngestionJobStatus.PENDING, IngestionJob.available_at <= cutoff
    ))
    running = await session.scalar(active_jobs.where(
        IngestionJob.status == IngestionJobStatus.RUNNING,
        or_(IngestionJob.started_at <= cutoff, IngestionJob.lease_expires_at <= now),
    ))
    has_job = select(IngestionJob.id).where(IngestionJob.document_version_id == DocumentVersion.id).exists()
    synchronous = await session.scalar(
        select(func.count()).select_from(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            Document.archived_at.is_(None), ~has_job, DocumentVersion.updated_at <= cutoff,
            DocumentVersion.status.in_((DocumentVersionStatus.UPLOADING, DocumentVersionStatus.PROCESSING,
                                        DocumentVersionStatus.INDEXING)),
        )
    )
    failures = await session.execute(
        select(func.count(), func.max(IngestionJob.completed_at)).select_from(IngestionJob).where(
            IngestionJob.status == IngestionJobStatus.FAILED,
            IngestionJob.completed_at >= now - timedelta(seconds=_FAILURE_WINDOW_SECONDS),
        )
    )
    failed, last_failure = failures.one()
    return UploadHealth(queued or 0, (running or 0) + (synchronous or 0), failed, last_failure)


def write_worker_heartbeat(broker_url: str, interval: int, stop: Event) -> None:
    """Refresh a short-lived queue marker even while the worker is handling an upload."""
    with Redis.from_url(broker_url, socket_connect_timeout=2, socket_timeout=2) as redis:
        while not stop.is_set():
            try:
                redis.set(WORKER_HEARTBEAT_KEY, "alive", ex=interval * 3)
            except RedisError as error:
                logger.warning("alert=worker_heartbeat_write_failed error_type=%s", type(error).__name__)
            stop.wait(interval)


async def worker_is_alive(broker_url: str) -> bool:
    redis = async_redis.Redis.from_url(broker_url, socket_connect_timeout=2, socket_timeout=2)
    try:
        return bool(await redis.exists(WORKER_HEARTBEAT_KEY))
    finally:
        await redis.aclose()


class OperationsMonitor:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._started: float | None = None
        self._next_check = 0.0
        self._worker_seen = False
        self._worker_missing = False
        self._stuck = False
        self._last_failure: datetime | None = None

    async def check(self, session_factory: async_sessionmaker[AsyncSession], *, now: float | None = None) -> None:
        tick = monotonic() if now is None else now
        if tick < self._next_check:
            return
        if self._started is None:
            self._started = tick
        self._next_check = tick + _CHECK_SECONDS

        try:
            async with asyncio.timeout(5), session_factory() as session:
                health = await upload_health(
                    session, stuck_seconds=self.settings.monitor_stuck_upload_seconds, now=datetime.now(UTC)
                )
        except (SQLAlchemyError, OSError, TimeoutError) as error:
            logger.warning("alert=upload_check_failed error_type=%s", type(error).__name__)
        else:
            stuck = bool(health.queued or health.processing)
            if stuck and not self._stuck:
                logger.warning("alert=stuck_upload queued=%d processing=%d", health.queued, health.processing)
            if self._stuck and not stuck:
                logger.info("recovered=stuck_upload")
            self._stuck = stuck
            if health.last_failure is not None and health.last_failure != self._last_failure:
                logger.warning("alert=failed_job recent_count=%d window_seconds=%d",
                               health.failed, _FAILURE_WINDOW_SECONDS)
                self._last_failure = health.last_failure

        if self.settings.background_processing_enabled:
            await self._check_worker(tick - self._started)

    async def _check_worker(self, uptime: float) -> None:
        expiry = self.settings.monitor_worker_heartbeat_seconds * 3
        try:
            async with asyncio.timeout(3):
                alive = await worker_is_alive(self.settings.celery_broker_url.get_secret_value())
        except (RedisError, TimeoutError, OSError) as error:
            logger.warning("alert=worker_check_failed error_type=%s", type(error).__name__)
            return
        self._worker_seen |= alive
        missing = not alive and (self._worker_seen or uptime >= expiry)
        if missing and not self._worker_missing:
            logger.warning("alert=worker_stopped heartbeat_expiry_seconds=%d", expiry)
        if self._worker_missing and alive:
            logger.info("recovered=worker_stopped")
        self._worker_missing = missing

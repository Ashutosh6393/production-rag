import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import IngestionJob, IngestionJobStatus, OutboxEvent


async def dispatch_one(session: AsyncSession, send_task: Callable[..., Any]) -> bool:
    """Send one saved message while the caller owns its database transaction."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before sending a saved message.")

    delayed_job = select(IngestionJob.id).where(
        OutboxEvent.event_type == "document.ingestion.requested",
        IngestionJob.tenant_id == OutboxEvent.tenant_id,
        OutboxEvent.payload["job_id"].as_string() == cast(IngestionJob.id, String),
        IngestionJob.status == IngestionJobStatus.PENDING,
        IngestionJob.available_at > func.clock_timestamp(),
    ).exists()
    message = await session.scalar(
        select(OutboxEvent)
        .where(OutboxEvent.published_at.is_(None), ~delayed_job)
        .order_by(OutboxEvent.created_at, OutboxEvent.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if message is None:
        return False
    if message.event_type != "document.ingestion.requested" or not isinstance(message.payload, dict):
        raise ValueError("Unsupported saved message.")
    try:
        job_id = str(UUID(message.payload["job_id"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("Saved message has an invalid job ID.") from None

    await asyncio.to_thread(
        send_task,
        "app.workers.process_document",
        args=[str(message.tenant_id), job_id],
        task_id=str(message.id),
    )
    message.published_at = func.clock_timestamp()
    await session.flush()
    return True


async def requeue_stale_message(session: AsyncSession) -> bool:
    """Make an old, still-pending job message eligible for sending again."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before requeueing a saved message.")
    message = await session.scalar(
        select(OutboxEvent)
        .join(IngestionJob, (OutboxEvent.tenant_id == IngestionJob.tenant_id) &
              (OutboxEvent.payload["job_id"].as_string() == cast(IngestionJob.id, String)))
        .where(
            OutboxEvent.event_type == "document.ingestion.requested",
            OutboxEvent.published_at <= func.clock_timestamp() - timedelta(minutes=5),
            IngestionJob.status == IngestionJobStatus.PENDING,
            IngestionJob.available_at <= func.clock_timestamp(),
        )
        .order_by(OutboxEvent.published_at, OutboxEvent.id)
        .limit(1)
        .with_for_update(of=(OutboxEvent, IngestionJob), skip_locked=True)
    )
    if message is None:
        return False
    message.published_at = None
    await session.flush()
    return True

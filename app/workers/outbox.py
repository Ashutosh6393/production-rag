import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OutboxEvent


async def dispatch_one(session: AsyncSession, send_task: Callable[..., Any]) -> bool:
    """Send one saved message while the caller owns its database transaction."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before sending a saved message.")

    message = await session.scalar(
        select(OutboxEvent)
        .where(OutboxEvent.published_at.is_(None))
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
    message.published_at = datetime.now(UTC)
    await session.flush()
    return True

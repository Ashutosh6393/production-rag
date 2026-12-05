import argparse
import asyncio
import logging
from functools import partial
from typing import Any

from celery import Celery
from kombu.exceptions import OperationalError as BrokerOperationalError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import func, select
from sqlalchemy.exc import InterfaceError
from sqlalchemy.exc import OperationalError as DatabaseOperationalError

from app.config import get_settings
from app.db.jobs import settle_expired_job
from app.db.models import IngestionJob, IngestionJobStatus
from app.db.session import Database
from app.workers.outbox import dispatch_one, requeue_stale_message

logger = logging.getLogger(__name__)


async def dispatch_pending(session_factory: Any, send_task: Any, limit: int | None = None) -> int:
    """Send waiting messages using a separate transaction for each one."""
    count = 0
    while limit is None or count < limit:
        async with session_factory.begin() as session:
            sent = await dispatch_one(session, send_task)
        if not sent:
            return count
        count += 1
    return count


async def settle_pending(session_factory: Any, limit: int = 100) -> int:
    """Settle a bounded set of expired jobs, one transaction at a time."""
    count = 0
    while count < limit:
        async with session_factory.begin() as session:
            job_id = await session.scalar(
                select(IngestionJob.id)
                .where(IngestionJob.status == IngestionJobStatus.RUNNING,
                       IngestionJob.lease_expires_at <= func.clock_timestamp())
                .order_by(IngestionJob.lease_expires_at, IngestionJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job_id is None:
                return count
            await settle_expired_job(session, job_id=job_id)
        count += 1
    return count


async def requeue_pending(session_factory: Any, limit: int = 100) -> int:
    """Make a bounded set of stale pending messages eligible to send again."""
    count = 0
    while count < limit:
        async with session_factory.begin() as session:
            requeued = await requeue_stale_message(session)
        if not requeued:
            return count
        count += 1
    return count


async def watch_pending(session_factory: Any, send_task: Any, *, stop: asyncio.Event, interval: float = 2) -> None:
    """Keep sending work and retry temporary connection failures."""
    while not stop.is_set():
        try:
            await settle_pending(session_factory)
            await requeue_pending(session_factory)
            await dispatch_pending(session_factory, send_task, 100)
        except (BrokerOperationalError, RedisConnectionError, RedisTimeoutError, DatabaseOperationalError,
                InterfaceError, OSError) as error:
            logger.warning("Message sender connection failed: %s", type(error).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass


async def run_dispatcher(database: Database, broker: Celery, *, watch: bool = False) -> int:
    """Send waiting work and close both connections."""
    try:
        send_task = partial(broker.send_task, queue="prod_rag_ingestion")
        if watch:
            await watch_pending(database.session_factory, send_task, stop=asyncio.Event())
            return 0
        return await dispatch_pending(database.session_factory, send_task)
    finally:
        try:
            await database.dispose()
        finally:
            broker.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Send saved job messages.")
    parser.add_argument("--watch", action="store_true", help="Keep checking for new messages.")
    args = parser.parse_args()
    settings = get_settings()
    database = Database(settings)
    broker = Celery("prod_rag", broker=settings.celery_broker_url.get_secret_value())
    try:
        count = asyncio.run(run_dispatcher(database, broker, watch=args.watch))
    except KeyboardInterrupt:
        return
    print(f"Sent {count} saved message(s).")


if __name__ == "__main__":
    main()

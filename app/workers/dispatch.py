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
from app.storage.s3 import S3Storage
from app.vector_store.exceptions import VectorStoreError
from app.vector_store.qdrant.client import QdrantClientManager
from app.vector_store.qdrant.collection import QdrantCollectionManager
from app.vector_store.qdrant.store import QdrantVectorStore
from app.workers.document_cleanup import cleanup_pending as cleanup_archived_documents
from app.workers.monitoring import OperationsMonitor
from app.workers.outbox import dispatch_one, requeue_stale_message
from app.workers.search_cleanup import cleanup_pending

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


async def watch_pending(
    session_factory: Any, send_task: Any, *, stop: asyncio.Event, interval: float = 2, search_store=None,
    upload_directory=None, s3_storage: S3Storage | None = None, monitor: OperationsMonitor | None = None,
) -> None:
    """Keep sending work and retry temporary connection failures."""
    while not stop.is_set():
        if monitor is not None:
            await monitor.check(session_factory)
        try:
            await settle_pending(session_factory)
            await requeue_pending(session_factory)
            await dispatch_pending(session_factory, send_task, 100)
        except (BrokerOperationalError, RedisConnectionError, RedisTimeoutError, DatabaseOperationalError,
                InterfaceError, OSError) as error:
            logger.warning("Message sender connection failed: %s", type(error).__name__)
        if search_store is not None:
            try:
                await cleanup_pending(session_factory, search_store)
            except (VectorStoreError, DatabaseOperationalError, InterfaceError, OSError) as error:
                logger.warning("Search cleanup failed: %s", type(error).__name__)
            if upload_directory is not None:
                try:
                    await cleanup_archived_documents(session_factory, search_store, upload_directory, s3_storage)
                except Exception as error:  # noqa: BLE001 - Failed storage cleanup is retried next pass.
                    logger.warning("Archived document cleanup failed: %s", type(error).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass


async def run_dispatcher(
    database: Database, broker: Celery, *, watch: bool = False, search_store=None,
    upload_directory=None, s3_storage: S3Storage | None = None, monitor: OperationsMonitor | None = None,
) -> int:
    """Send waiting work and close both connections."""
    try:
        send_task = partial(broker.send_task, queue="prod_rag_ingestion")
        if watch:
            await watch_pending(database.session_factory, send_task, stop=asyncio.Event(), search_store=search_store,
                                upload_directory=upload_directory, s3_storage=s3_storage, monitor=monitor)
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
    logging.basicConfig(level=logging.INFO)
    database = Database(settings)
    broker = Celery("prod_rag", broker=settings.celery_broker_url.get_secret_value())
    client = None
    storage = None
    try:
        if args.watch:
            from app.storage.s3 import create_s3_storage

            client = QdrantClientManager(settings)
            store = QdrantVectorStore(client, QdrantCollectionManager(client, settings), settings)
            storage = create_s3_storage(settings)
        else:
            store = None
        monitor = OperationsMonitor(settings) if args.watch else None
        count = asyncio.run(run_dispatcher(database, broker, watch=args.watch, search_store=store,
                                           upload_directory=settings.local_upload_directory,
                                           s3_storage=storage, monitor=monitor))
    except KeyboardInterrupt:
        return
    finally:
        if client is not None:
            client.close()
        if storage is not None:
            storage.close()
    print(f"Sent {count} saved message(s).")


if __name__ == "__main__":
    main()

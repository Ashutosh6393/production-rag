import argparse
import asyncio
import logging
from functools import partial
from typing import Any

from celery import Celery
from kombu.exceptions import OperationalError as BrokerOperationalError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import InterfaceError
from sqlalchemy.exc import OperationalError as DatabaseOperationalError

from app.config import get_settings
from app.db.session import Database
from app.workers.outbox import dispatch_one

logger = logging.getLogger(__name__)


async def dispatch_pending(session_factory: Any, send_task: Any) -> int:
    """Send waiting messages using a separate transaction for each one."""
    count = 0
    while True:
        async with session_factory.begin() as session:
            sent = await dispatch_one(session, send_task)
        if not sent:
            return count
        count += 1


async def watch_pending(session_factory: Any, send_task: Any, *, stop: asyncio.Event, interval: float = 2) -> None:
    """Keep sending work and retry temporary connection failures."""
    while not stop.is_set():
        try:
            await dispatch_pending(session_factory, send_task)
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

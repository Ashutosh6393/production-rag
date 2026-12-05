import asyncio
from functools import partial
from typing import Any

from celery import Celery

from app.config import get_settings
from app.db.session import Database
from app.workers.outbox import dispatch_one


async def dispatch_pending(session_factory: Any, send_task: Any) -> int:
    """Send waiting messages using a separate transaction for each one."""
    count = 0
    while True:
        async with session_factory.begin() as session:
            sent = await dispatch_one(session, send_task)
        if not sent:
            return count
        count += 1


async def run_dispatcher(database: Database, broker: Celery) -> int:
    """Send waiting work and close both connections."""
    try:
        return await dispatch_pending(
            database.session_factory, partial(broker.send_task, queue="prod_rag_ingestion")
        )
    finally:
        try:
            await database.dispose()
        finally:
            broker.close()


def main() -> None:
    settings = get_settings()
    database = Database(settings)
    broker = Celery("prod_rag", broker=settings.celery_broker_url.get_secret_value())
    count = asyncio.run(run_dispatcher(database, broker))
    print(f"Sent {count} saved message(s).")


if __name__ == "__main__":
    main()

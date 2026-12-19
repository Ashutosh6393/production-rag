import asyncio
from threading import Event, Thread
from uuid import UUID

from celery import Celery
from celery.signals import worker_ready, worker_shutdown

from app.config import get_settings
from app.db.session import Database
from app.indexing.service import IndexingService
from app.ingestion.factory import create_ingestion_service
from app.ingestion.processing import DocumentProcessingService
from app.storage.s3 import create_s3_storage
from app.vector_store.qdrant.client import QdrantClientManager
from app.vector_store.qdrant.collection import QdrantCollectionManager
from app.vector_store.qdrant.store import QdrantVectorStore
from app.workers.monitoring import write_worker_heartbeat
from app.workers.processing import process_job

celery_app = Celery("prod_rag", broker=get_settings().celery_broker_url.get_secret_value())
celery_app.conf.update(task_default_queue="prod_rag_ingestion", task_acks_late=True, worker_prefetch_multiplier=1)
_heartbeat_stop = Event()
_heartbeat_thread: Thread | None = None


@worker_ready.connect
def start_monitoring_heartbeat(sender, **_kwargs) -> None:
    global _heartbeat_thread
    if sender.app is not celery_app or (_heartbeat_thread and _heartbeat_thread.is_alive()):
        return
    settings = get_settings()
    _heartbeat_stop.clear()
    _heartbeat_thread = Thread(
        target=write_worker_heartbeat, name="ingestion-heartbeat", daemon=True,
        args=(settings.celery_broker_url.get_secret_value(), settings.monitor_worker_heartbeat_seconds, _heartbeat_stop),
    )
    _heartbeat_thread.start()


@worker_shutdown.connect
def stop_monitoring_heartbeat(sender, **_kwargs) -> None:
    if sender.app is celery_app:
        _heartbeat_stop.set()


async def run_worker_job(tenant_id: UUID, job_id: UUID) -> bool:
    """Run one job and close its database and search connections."""
    settings = get_settings()
    database = Database(settings)
    qdrant = None
    storage = None
    try:
        qdrant = QdrantClientManager(settings)
        collection = QdrantCollectionManager(qdrant, settings)
        vector_store = QdrantVectorStore(qdrant, collection, settings)
        processor = DocumentProcessingService(
            database=database,
            ingestion_factory=lambda: create_ingestion_service(
                api_key=settings.openai_api_key.get_secret_value() if settings.openai_api_key else None,
                ocr_enabled=settings.ocr_enabled, ocr_language=settings.ocr_language,
                ocr_tessdata_dir=settings.ocr_tessdata_dir,
            ),
            indexing_service=IndexingService(vector_store),
        )
        storage = create_s3_storage(settings)
        return await process_job(
            database, processor, settings.local_upload_directory, tenant_id=tenant_id, job_id=job_id, s3_storage=storage
        )
    finally:
        try:
            await database.dispose()
        finally:
            try:
                if qdrant is not None:
                    qdrant.close()
            finally:
                if storage is not None:
                    storage.close()


@celery_app.task(bind=True, name="app.workers.process_document")
def process_document(self, tenant_id: str, job_id: str) -> bool:
    """Handle one queue message without exposing source text in errors."""
    try:
        tenant_uuid, job_uuid = UUID(tenant_id), UUID(job_id)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid job identifier.") from None
    try:
        return asyncio.run(run_worker_job(tenant_uuid, job_uuid))
    except Exception:  # noqa: BLE001 - Queue errors must not include document content.
        raise self.retry(
            exc=RuntimeError("Document processing failed."),
            countdown=2 ** min(self.request.retries, 5),
            max_retries=5,
        ) from None

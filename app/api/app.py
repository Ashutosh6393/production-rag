import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import redis.asyncio as redis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.auth import Auth0TokenVerifier
from app.api.routes.documents import require_local_api_key
from app.api.routes.documents import router as documents_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.search import router as search_router
from app.api.routes.users import router as users_router
from app.config import get_settings
from app.db.session import Database
from app.indexing.service import IndexingService
from app.ingestion.factory import create_ingestion_service
from app.ingestion.processing import DocumentProcessingService
from app.retrieval.reranking import LocalCrossEncoder, RerankingService
from app.storage.s3 import create_s3_storage
from app.vector_store.exceptions import VectorStoreError
from app.vector_store.qdrant.client import QdrantClientManager
from app.vector_store.qdrant.collection import QdrantCollectionManager
from app.vector_store.qdrant.store import QdrantVectorStore


def validate_auth_startup(settings) -> Auth0TokenVerifier | None:
    if settings.auth_mode == "auth0":
        return Auth0TokenVerifier(issuer=f"https://{settings.auth0_domain}/", audience=settings.auth0_audience,
                                  required_scope=settings.auth0_required_scope)
    require_local_api_key(settings)
    return None


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    verifier = validate_auth_startup(settings)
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
    except Exception:
        await database.dispose()
        try:
            if qdrant is not None:
                qdrant.close()
        finally:
            if storage is not None:
                storage.close()
        raise

    application.state.database = database
    application.state.auth0_verifier = verifier
    application.state.qdrant = qdrant
    application.state.settings = settings
    application.state.document_processor = processor
    application.state.vector_store = vector_store
    application.state.s3_storage = storage
    application.state.reranker = (
        RerankingService(LocalCrossEncoder(settings.workspace_rerank_cache_dir,
                                           model_dir=settings.workspace_rerank_model_dir),
                         timeout=settings.workspace_rerank_timeout_seconds)
        if settings.workspace_rerank_enabled else None
    )
    try:
        yield
    finally:
        try:
            await database.dispose()
        finally:
            try:
                qdrant.close()
            finally:
                if storage is not None:
                    storage.close()


app = FastAPI(title="prod-rag", lifespan=lifespan)
app.include_router(documents_router)
app.include_router(jobs_router)
app.include_router(search_router)
app.include_router(users_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
async def readiness(request: Request) -> JSONResponse:
    database = request.app.state.database
    qdrant = request.app.state.qdrant
    try:
        async with database.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        database_status = "ready"
    except SQLAlchemyError:
        database_status = "unavailable"

    try:
        await asyncio.to_thread(qdrant.health_check)
        qdrant_status = "ready"
    except VectorStoreError:
        qdrant_status = "unavailable"

    services = {"database": database_status, "qdrant": qdrant_status}
    if request.app.state.settings.background_processing_enabled:
        try:
            async with asyncio.timeout(3):
                client = redis.Redis.from_url(
                    request.app.state.settings.celery_broker_url.get_secret_value(),
                    socket_connect_timeout=2, socket_timeout=2,
                )
                try:
                    services["redis"] = "ready" if await client.ping() else "unavailable"
                finally:
                    await client.aclose()
        except (RedisError, OSError, ValueError, TimeoutError):
            services["redis"] = "unavailable"

    ready = all(status == "ready" for status in services.values())
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not_ready",
            "services": services,
        },
    )

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes.documents import require_local_api_key
from app.api.routes.documents import router as documents_router
from app.config import get_settings
from app.db.session import Database
from app.vector_store.exceptions import VectorStoreError
from app.vector_store.qdrant.client import QdrantClientManager


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    require_local_api_key(settings)
    database = Database(settings)
    try:
        qdrant = QdrantClientManager(settings)
    except Exception:
        await database.dispose()
        raise

    application.state.database = database
    application.state.qdrant = qdrant
    application.state.settings = settings
    try:
        yield
    finally:
        try:
            await database.dispose()
        finally:
            qdrant.close()


app = FastAPI(title="prod-rag", lifespan=lifespan)
app.include_router(documents_router)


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

    ready = database_status == qdrant_status == "ready"
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not_ready",
            "services": {"database": database_status, "qdrant": qdrant_status},
        },
    )

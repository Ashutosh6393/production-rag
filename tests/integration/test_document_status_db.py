import asyncio
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes.documents import router
from app.config import Settings
from app.db.models import (
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    DocumentVersion,
    DocumentVersionStatus,
    Tenant,
)
from app.db.session import Database


def test_document_lookup_enforces_access_and_returns_latest():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")
    principal = uuid4()

    async def seed():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                local = await session.scalar(select(Tenant).where(Tenant.slug == "local"))
                if local is None:
                    local = Tenant(name="Local", slug="local")
                    session.add(local)
                    await session.flush()
                was_active = local.is_active
                local.is_active = True
                other = Tenant(name="Other", slug=f"other-{uuid4().hex}")
                session.add(other)
                await session.flush()
                docs = [Document(tenant_id=local.id, title="Allowed"), Document(tenant_id=local.id, title="Denied"),
                        Document(tenant_id=local.id, title="Archived", archived_at=datetime.now(UTC)),
                        Document(tenant_id=other.id, title="Other"),
                        Document(tenant_id=local.id, title="Also allowed")]
                session.add_all(docs)
                await session.flush()
                for document, permission in zip(docs, [DocumentPermission.READ, DocumentPermission.WRITE,
                                                        DocumentPermission.READ, DocumentPermission.READ,
                                                        DocumentPermission.READ], strict=True):
                    session.add(DocumentACL(tenant_id=document.tenant_id, document_id=document.id,
                                            principal_type=DocumentACLPrincipalType.USER,
                                            principal_id=principal, permission=permission))
                versions = [DocumentVersion(tenant_id=local.id, document_id=docs[0].id, version_number=n,
                    status=status, original_filename=f"v{n}.txt", media_type="text/plain",
                    source_object_key=uuid4().hex + ".txt", content_sha256="a" * 64, size_bytes=1)
                    for n, status in [(1, DocumentVersionStatus.READY), (2, DocumentVersionStatus.QUEUED)]]
                session.add_all(versions)
                await session.flush()
                docs[0].published_version_id = versions[0].id
                return local.id, was_active, [document.id for document in docs], [version.id for version in versions]
        finally:
            await engine.dispose()

    async def set_active(tenant_id, active):
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                await connection.execute(update(Tenant).where(Tenant.id == tenant_id).values(is_active=active))
        finally:
            await engine.dispose()

    tenant_id, was_active, ids, versions = asyncio.run(seed())
    settings = Settings(_env_file=None, database_url=SecretStr(url), local_api_key=SecretStr("test-local-api-key"),
                        local_principal_id=principal)

    @asynccontextmanager
    async def lifespan(app):
        database = Database(settings)
        app.state.database = database
        app.state.settings = settings
        try:
            yield
        finally:
            await database.dispose()

    app = FastAPI(lifespan=lifespan)
    app.include_router(router)
    try:
        with TestClient(app) as client:
            headers = {"X-API-Key": "test-local-api-key"}
            result = client.get(f"/documents/{ids[0]}", headers=headers)
            assert result.status_code == 200
            assert result.json()["published_version_id"] == str(versions[0])
            assert result.json()["latest_version"]["version_id"] == str(versions[1])
            assert result.json()["latest_version"]["status"] == "QUEUED"
            for document_id in [*ids[1:4], uuid4()]:
                assert client.get(f"/documents/{document_id}", headers=headers).status_code == 404
            page1 = client.get("/documents?limit=1", headers=headers)
            assert page1.status_code == 200
            assert page1.json()["next_after"]
            page2 = client.get("/documents", params={"limit": 1, "after": page1.json()["next_after"]}, headers=headers)
            assert page2.status_code == 200 and page2.json()["next_after"] is None
            assert {page1.json()["documents"][0]["document_id"], page2.json()["documents"][0]["document_id"]} == {
                str(ids[0]), str(ids[4])
            }
            asyncio.run(set_active(tenant_id, False))
            assert client.get(f"/documents/{ids[0]}", headers=headers).status_code == 404
            assert client.get("/documents", headers=headers).json()["documents"] == []
    finally:
        asyncio.run(set_active(tenant_id, was_active))

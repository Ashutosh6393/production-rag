import asyncio
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from qdrant_client import QdrantClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.answering.schemas import GeneratedAnswer
from app.answering.service import AnswerService
from app.api.auth import VerifiedIdentity
from app.api.routes import documents, search
from app.config import Settings
from app.db.models import (
    Chunk,
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    DocumentVersion,
    IngestionJob,
    IngestionJobStatus,
    OutboxEvent,
    SearchWriteAttempt,
    Tenant,
    User,
    WorkspaceMembership,
)
from app.indexing.service import IndexingService
from app.ingestion.embeddings.base import EmbeddingProvider
from app.ingestion.embeddings.schemas import EmbeddingBatchResult
from app.ingestion.factory import create_ingestion_service
from app.ingestion.processing import DocumentProcessingService
from app.retrieval.service import RetrievalService
from app.vector_store.qdrant.client import QdrantClientManager
from app.vector_store.qdrant.collection import QdrantCollectionManager
from app.vector_store.qdrant.store import QdrantVectorStore
from app.workers.processing import process_job


def test_admin_can_retry_and_replace_while_search_keeps_the_last_ready_file(monkeypatch, tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        settings = Settings(_env_file=None, auth_mode="auth0", auth0_domain="example.auth0.com",
                            auth0_audience="api", auth0_client_id="client", auth0_required_scope="read",
                            background_processing_enabled=True, local_upload_directory=tmp_path, openai_api_key="test")
        engine = create_async_engine(url)
        database = SimpleNamespace(session_factory=async_sessionmaker(engine, expire_on_commit=False))
        app = FastAPI()
        app.include_router(documents.router)
        app.include_router(search.router)
        app.state.settings = settings
        app.state.database = database
        app.state.s3_storage = None
        tenant = Tenant(id=uuid4(), name="Team", slug=uuid4().hex)
        users = {name: User(id=uuid4(), issuer="https://example.auth0.com/", subject=uuid4().hex)
                 for name in ("owner", "reader", "other-admin")}
        app.state.auth0_verifier = SimpleNamespace(verify=lambda token: VerifiedIdentity(
            issuer=users[token].issuer, subject=users[token].subject))
        qdrant = QdrantClient(":memory:")
        manager = QdrantClientManager(settings, client=qdrant)
        store = QdrantVectorStore(manager, QdrantCollectionManager(manager, settings), settings)
        app.state.vector_store = store

        def vectors(texts):
            return EmbeddingBatchResult(model_name="test", vectors=tuple((1.0, 0.0) for _ in texts))

        embedding = Mock(spec=EmbeddingProvider)
        embedding.embed.side_effect = vectors
        indexing = IndexingService(store)
        original_index = indexing.index
        fail_index = False

        def index(*args, **kwargs):
            # Fail after writing to simulate an unfinished attempt with both stored chunks and vectors.
            original_index(*args, **kwargs)
            if fail_index:
                raise RuntimeError("Test indexing error")

        monkeypatch.setattr(indexing, "index", index)
        processor = DocumentProcessingService(database=database, indexing_service=indexing,
                                              ingestion_factory=lambda: create_ingestion_service(
                                                  embedding_provider=embedding))
        app.state.document_processor = processor
        provider = Mock()
        provider.generate.side_effect = lambda _, evidence: GeneratedAnswer(
            answer=evidence[0].text, citation_chunk_ids=(evidence[0].chunk_id,))
        monkeypatch.setattr(search, "build_search_services", lambda *_: (
            Mock(), RetrievalService(embedding, store), AnswerService(provider)))

        def headers(actor):
            return {"Authorization": f"Bearer {actor}", "X-Workspace-ID": str(tenant.id)}

        async def work(upload):
            return await process_job(database, processor, tmp_path, tenant_id=tenant.id,
                                     job_id=UUID(upload["job_id"]))

        try:
            async with database.session_factory.begin() as session:
                session.add_all([tenant, *users.values()])
                await session.flush()
                session.add_all([WorkspaceMembership(tenant_id=tenant.id, user_id=user.id,
                                role="MEMBER" if name == "reader" else "ADMIN") for name, user in users.items()])

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                async def upload(path, filename, text, actor="owner"):
                    return await client.post(path, content=text.encode(), headers=headers(actor) | {
                        "Content-Type": "text/plain", "X-Filename": filename})

                old_text = "The travel allowance is 25 dollars."
                new_text = "The travel allowance is 40 dollars."
                original = await upload("/documents", "travel-2025.txt", old_text)
                assert original.status_code == 202, original.text
                original = original.json()
                document_id = original["document_id"]
                path = f"/documents/{document_id}"
                fail_index = True
                with pytest.raises(RuntimeError, match="Test indexing error"):
                    await work(original)
                async with database.session_factory.begin() as session:
                    session.add_all([DocumentACL(tenant_id=tenant.id, document_id=UUID(document_id),
                        principal_type=DocumentACLPrincipalType.USER, principal_id=users[name].id,
                        permission=DocumentPermission.READ) for name in ("reader", "other-admin")])

                retry = f"{path}/retry"
                replace = f"{path}/versions"
                assert (await client.post(retry, headers=headers("reader"))).status_code == 403
                assert (await client.post(retry, headers=headers("other-admin"))).status_code == 404
                assert (await upload(replace, "travel-2026.txt", new_text, "reader")).status_code == 403
                assert (await upload(replace, "travel-2026.txt", new_text, "other-admin")).status_code == 404
                assert len(list(tmp_path.iterdir())) == 1

                attempts = await asyncio.gather(*(client.post(retry, headers=headers("owner")) for _ in range(2)))
                assert sorted(item.status_code for item in attempts) == [202, 409]
                retried = next(item.json() for item in attempts if item.status_code == 202)
                assert retried["version_id"] == original["version_id"]
                assert retried["job_id"] != original["job_id"]
                assert len(list(tmp_path.iterdir())) == 1
                assert not await work(original)
                fail_index = False
                assert await work(retried)

                async def assert_searches(version, name, text):
                    for route, scope in (("/search/workspace", {}), ("/search", {"document_id": document_id})):
                        result = await client.post(route, headers=headers("reader"),
                                                   json=scope | {"query": "What is the travel allowance?"})
                        assert result.status_code == 200, result.text
                        data = result.json()
                        assert data["answer"] == text
                        assert [citation["source_name"] for citation in data["citations"]] == [name]
                    listed = await client.get("/documents", headers=headers("reader"))
                    [item] = listed.json()["documents"]
                    assert item["published_version_id"] == version["version_id"]
                    assert item["published_filename"] == name

                await assert_searches(original, "travel-2025.txt", old_text)
                assert (await client.post(retry, headers=headers("owner"))).status_code == 409
                replacement = await upload(replace, "travel-2026.txt", new_text)
                assert replacement.status_code == 202, replacement.text
                replacement = replacement.json()
                assert replacement["document_id"] == document_id
                assert replacement["version_id"] != original["version_id"]
                assert (await upload(replace, "conflict.txt", "Conflicting content")).status_code == 409
                await assert_searches(original, "travel-2025.txt", old_text)
                fail_index = True
                with pytest.raises(RuntimeError, match="Test indexing error"):
                    await work(replacement)
                await assert_searches(original, "travel-2025.txt", old_text)

                retry_replacement = await client.post(retry, headers=headers("owner"))
                assert retry_replacement.status_code == 202
                fail_index = False
                assert await work(retry_replacement.json())
                await assert_searches(replacement, "travel-2026.txt", new_text)
                async with database.session_factory.begin() as session:
                    jobs = await session.scalars(select(IngestionJob).where(IngestionJob.document_id == UUID(document_id)))
                    assert sorted(job.status for job in jobs) == [IngestionJobStatus.FAILED, IngestionJobStatus.FAILED,
                        IngestionJobStatus.SUCCEEDED, IngestionJobStatus.SUCCEEDED]
                    versions = await session.scalars(select(DocumentVersion.version_number).where(
                        DocumentVersion.document_id == UUID(document_id)))
                    assert sorted(versions) == [1, 2]

                # The local setup can also retry immediately, without a separate worker.
                settings.background_processing_enabled = False
                fail_index = True
                direct = await upload("/documents", "local-guide.txt", "A separate local guide.")
                assert direct.status_code == 503 and direct.json()["status"] == "FAILED"
                direct_id = direct.json()["version_id"]
                direct_retry = f"/documents/{direct.json()['document_id']}/retry"
                async with database.session_factory.begin() as session:
                    direct_version = await session.get(DocumentVersion, UUID(direct_id))
                    source = tmp_path / direct_version.source_object_key
                saved_bytes = source.read_bytes()
                source.unlink()
                assert (await client.post(direct_retry, headers=headers("owner"))).status_code == 409
                source.write_bytes(saved_bytes)
                fail_index = False
                direct = await client.post(direct_retry, headers=headers("owner"))
                assert direct.status_code == 200 and direct.json()["status"] == "READY"
                assert direct.json()["version_id"] == direct_id
        finally:
            qdrant.close()
            async with database.session_factory.begin() as session:
                for model in (OutboxEvent, SearchWriteAttempt, IngestionJob, Chunk, DocumentACL):
                    await session.execute(delete(model).where(model.tenant_id == tenant.id))
                await session.execute(update(Document).where(Document.tenant_id == tenant.id)
                                      .values(published_version_id=None))
                for model in (DocumentVersion, Document, WorkspaceMembership):
                    await session.execute(delete(model).where(model.tenant_id == tenant.id))
                await session.execute(delete(User).where(User.id.in_([user.id for user in users.values()])))
                await session.execute(delete(Tenant).where(Tenant.id == tenant.id))
            await engine.dispose()

    asyncio.run(check())

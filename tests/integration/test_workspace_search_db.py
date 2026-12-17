import asyncio
import os
from datetime import UTC, datetime, timedelta
from math import log
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from qdrant_client import QdrantClient, models
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.answering.schemas import GeneratedAnswer
from app.answering.service import AnswerService
from app.api.auth import VerifiedIdentity
from app.api.routes import search
from app.config import Settings
from app.db.models import (
    Chunk,
    ChunkLexical,
    ChunkTerm,
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    DocumentVersion,
    DocumentVersionStatus,
    Tenant,
    User,
    WorkspaceMembership,
)
from app.ingestion.embeddings.schemas import EmbeddingBatchResult
from app.retrieval.service import RetrievalService
from app.vector_store.qdrant.client import QdrantClientManager
from app.vector_store.qdrant.collection import QdrantCollectionManager
from app.vector_store.qdrant.store import QdrantVectorStore


@pytest.mark.parametrize("revoke", [False, True])
@pytest.mark.parametrize(("mode", "rerank"), [("dense", False), ("hybrid", False), ("hybrid", True)])
def test_workspace_answer_uses_only_current_readable_sources(monkeypatch, tmp_path, revoke, mode, rerank):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        conf = Settings(_env_file=None, auth_mode="auth0", auth0_domain="example.auth0.com",
                        auth0_audience="api", auth0_client_id="client", auth0_required_scope="read",
                        openai_api_key="test", workspace_search_mode=mode)
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tenant = Tenant(id=uuid4(), name="Team", slug=uuid4().hex)
        elsewhere = Tenant(id=uuid4(), name="Other", slug=uuid4().hex)
        user = User(id=uuid4(), issuer="https://example.auth0.com/", subject=str(uuid4()))
        app = FastAPI()
        app.include_router(search.router)
        app.state.settings = conf
        app.state.database = SimpleNamespace(session_factory=factory)
        app.state.auth0_verifier = SimpleNamespace(
            verify=lambda _: VerifiedIdentity(issuer=user.issuer, subject=user.subject))
        qdrant = QdrantClient(":memory:")
        manager = QdrantClientManager(conf, client=qdrant)
        collection = QdrantCollectionManager(manager, conf)
        store = QdrantVectorStore(manager, collection, conf)
        app.state.vector_store = store
        if rerank:
            from app.retrieval.reranking import RerankingService

            def rank(_question, evidence):
                assert {item.source_name for item in evidence} <= {"guide.pdf", "policy.txt"}
                return [item.chunk_id for item in reversed(evidence)]

            app.state.reranker = RerankingService(rank, timeout=1)
        collection.ensure_collection(vector_size=2)
        embedding = Mock()
        embedding.embed.return_value = EmbeddingBatchResult(model_name="test", vectors=((1.0, 0.0),))
        provider = Mock()
        retrieval = RetrievalService(embedding, store)
        answers = AnswerService(provider)
        monkeypatch.setattr(search, "build_search_services", lambda *_: (Mock(), retrieval, answers))
        docs = []
        versions = []
        names = ("guide.pdf", "policy.txt", "private.txt", "outside.txt", "unfinished.txt")
        try:
            async with factory.begin() as session:
                session.add_all([tenant, elsewhere, user])
                await session.flush()
                session.add(WorkspaceMembership(tenant_id=tenant.id, user_id=user.id, role="MEMBER"))
                for i, filename in enumerate(names):
                    owner = elsewhere.id if i == 3 else tenant.id
                    document = Document(id=uuid4(), tenant_id=owner, title=filename)
                    docs.append(document)
                    session.add(document)
                    await session.flush()
                    version = DocumentVersion(id=uuid4(), tenant_id=owner, document_id=document.id,
                        version_number=1, status=DocumentVersionStatus.READY, source_object_key=uuid4().hex + ".txt",
                        original_filename=filename, media_type="text/plain", content_sha256="a" * 64, size_bytes=1,
                        search_write_id=uuid4() if i == 0 else None)
                    versions.append(version)
                    session.add(version)
                    await session.flush()
                    if i != 4:
                        document.published_version_id = version.id
                    if i in (0, 1, 3, 4):
                        session.add(DocumentACL(tenant_id=owner, document_id=document.id, principal_id=user.id,
                            principal_type=DocumentACLPrincipalType.USER, permission=DocumentPermission.READ))
                    public_text = "rules rules XZ-410" if i == 0 else "rules public policy"
                    hidden_text = "secret-zebra rules rules rules"
                    session.add(Chunk(tenant_id=owner, document_id=document.id, document_version_id=version.id,
                        chunk_id="shared-label", chunk_index=0, text=public_text if i < 2 else hidden_text, source_name=filename,
                        page_numbers=[2] if i == 0 else []))
                    # In hybrid mode the policy is found only by its words.
                    if mode == "hybrid" and i == 1:
                        continue
                    qdrant.upsert(conf.qdrant_collection_name, [models.PointStruct(id=str(uuid4()),
                        vector=[0.6, 0.8] if i < 2 else [1.0, 0.0],
                        payload={"tenant_id": str(owner), "document_id": str(document.id),
                                 "version_id": str(version.search_write_id or version.id), "chunk_id": "shared-label",
                                 "chunk_index": 0, "text": "Wrong index text", "source_name": "Wrong index name"})])
                qdrant.upsert(conf.qdrant_collection_name, [models.PointStruct(id=str(uuid4()), vector=[1.0, 0.0],
                    payload={"tenant_id": str(tenant.id), "document_id": str(docs[0].id),
                             "version_id": str(versions[0].id), "chunk_id": "stale", "chunk_index": 1,
                             "text": "Old attempt", "source_name": "old.txt"})])
            loop = asyncio.get_running_loop()
            seen = []

            async def remove_grant():
                async with factory.begin() as session:
                    await session.execute(delete(DocumentACL).where(DocumentACL.document_id == docs[0].id))

            def generate(question, evidence):
                seen.append({item.source_name for item in evidence})
                expected = {"guide.pdf": "rules rules XZ-410", "policy.txt": "rules public policy"}
                assert all(item.text == expected[item.source_name] for item in evidence)
                if question == "What is secret-zebra?":
                    return None
                if revoke and len(seen) == 1:
                    asyncio.run_coroutine_threadsafe(remove_grant(), loop).result(timeout=5)
                    policy = next(item for item in evidence if item.source_name == "policy.txt")
                    return GeneratedAnswer(answer="Discard this answer", citation_chunk_ids=(policy.chunk_id,))
                return GeneratedAnswer(answer="Current answer", citation_chunk_ids=tuple(i.chunk_id for i in evidence))

            provider.generate.side_effect = generate
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                headers = {"Authorization": "Bearer valid", "X-Workspace-ID": str(tenant.id)}
                response = await client.post("/search/workspace", headers=headers, json={"query": "What are the rules?"})
                assert response.status_code == 200, response.text
                data = response.json()
                assert data["answer"] == "Current answer"
                assert data["status"] == "answered"
                expected = {"policy.txt": []} if revoke else {"guide.pdf": [2], "policy.txt": []}
                assert {item["source_name"]: item["page_numbers"] for item in data["citations"]} == expected
                assert all(item["chunk_id"] == "shared-label" for item in data["citations"])
                assert seen == ([{"guide.pdf", "policy.txt"}, {"policy.txt"}] if revoke
                                else [{"guide.pdf", "policy.txt"}])
                assert embedding.embed.call_count == (2 if revoke else 1)
                assert (await client.post("/search/workspace", headers=headers | {"X-Workspace-ID": str(elsewhere.id)},
                                          json={"query": "What are the rules?"})).status_code == 403
                secret = await client.post("/search/workspace", headers=headers, json={"query": "What is secret-zebra?"})
                assert secret.json() == {"status": "no_evidence", "answer": None, "citations": []}
                assert all("private.txt" not in sources for sources in seen)
            if mode == "hybrid" and not revoke:
                from app.api.access import readable_documents
                from app.retrieval.lexical import search_lexical
                from scripts.backfill_lexical_index import backfill_batch

                async with factory() as session:
                    scope = readable_documents(tenant_id=tenant.id, user_id=user.id).with_only_columns(
                        Document.id, Document.published_version_id,
                    )
                    args = (session, scope, tenant.id, [version.id for version in versions])
                    bm25 = await search_lexical(*args, query="rules")
                    tfidf = await search_lexical(*args, query="rules", ranker="tfidf")
                    keyword = await search_lexical(*args, query="XZ-410", ranker="keyword")
                    assert [hit.document_id for hit in bm25] == [str(docs[0].id), str(docs[1].id)]
                    assert bm25[0].score == pytest.approx(log(1.2) * 4.4 / (2 + 1.2 * (0.25 + 0.75 * 5 / 4)))
                    assert tfidf[0].score == pytest.approx(1 + log(2))
                    assert keyword[0].document_id == str(docs[0].id)
                    assert keyword[0].score == 3
                    assert await search_lexical(*args, query="secret-zebra") == []
                    assert await search_lexical(*args, query="?!") == []
                    await session.execute(delete(Chunk).where(Chunk.document_id == docs[2].id))
                    assert await search_lexical(*args, query="rules") == bm25
                # Simulate two legacy passages, then commit one batch at a time.
                async with factory.begin() as session:
                    public_rows = select(Chunk.id).where(Chunk.document_id.in_([docs[0].id, docs[1].id]))
                    await session.execute(delete(ChunkLexical).where(ChunkLexical.chunk_row_id.in_(public_rows)))
                async with factory.begin() as session:
                    assert await backfill_batch(session, 1, tenant_id=tenant.id) == 1
                async with factory.begin() as session:
                    # New ingest writes postings immediately, even between backfill batches.
                    new_chunk = Chunk(tenant_id=tenant.id, document_id=docs[4].id, document_version_id=versions[4].id,
                                      chunk_id="new-chunk", chunk_index=1, text="new rules", source_name="new.txt",
                                      page_numbers=[])
                    session.add(new_chunk)
                    await session.flush()
                    assert await session.get(ChunkLexical, new_chunk.id) is not None
                async with factory() as session:
                    assert await search_lexical(session, *args[1:], query="rules") == []
                async with factory.begin() as session:
                    assert await backfill_batch(session, 1, tenant_id=tenant.id) == 1
                async with factory.begin() as session:
                    assert await backfill_batch(session, 1, tenant_id=tenant.id) == 0
                    assert await search_lexical(session, *args[1:], query="rules") == bm25
                async with factory() as session:
                    await session.execute(update(Chunk).where(Chunk.document_id == docs[0].id)
                                          .values(text="replacement text"))
                    assert [hit.document_id for hit in await search_lexical(session, *args[1:], query="rules")] == [
                        str(docs[1].id),
                    ]
                    await session.rollback()
                    assert await search_lexical(session, *args[1:], query="rules") == bm25
                async with factory.begin() as session:
                    archived = await session.get(Document, docs[0].id)
                    archived.archived_at = datetime.now(UTC) - timedelta(hours=2)
                    archived_chunk_id = await session.scalar(select(Chunk.id).where(Chunk.document_id == docs[0].id))
                async with factory() as session:
                    assert [hit.document_id for hit in await search_lexical(session, *args[1:], query="rules")] == [
                        str(docs[1].id),
                    ]
                from app.workers.document_cleanup import cleanup_one

                assert await cleanup_one(factory, store, tmp_path)
                async with factory() as session:
                    assert await session.get(Chunk, archived_chunk_id) is not None
                    assert await session.get(ChunkLexical, archived_chunk_id) is None
                    assert await session.scalar(select(ChunkTerm).where(ChunkTerm.chunk_row_id == archived_chunk_id)) is None
        finally:
            qdrant.close()
            async with factory.begin() as session:
                for model in (Chunk, DocumentACL):
                    await session.execute(delete(model).where(model.tenant_id.in_([tenant.id, elsewhere.id])))
                await session.execute(update(Document).where(Document.tenant_id.in_([tenant.id, elsewhere.id]))
                                      .values(published_version_id=None))
                for model in (DocumentVersion, Document, WorkspaceMembership):
                    await session.execute(delete(model).where(model.tenant_id.in_([tenant.id, elsewhere.id])))
                await session.execute(delete(User).where(User.id == user.id))
                await session.execute(delete(Tenant).where(Tenant.id.in_([tenant.id, elsewhere.id])))
            await engine.dispose()

    asyncio.run(check())

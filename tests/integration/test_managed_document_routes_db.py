import asyncio
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.auth import InvalidAccessToken, VerifiedIdentity
from app.api.routes.documents import router as documents_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.search import router as search_router
from app.config import Settings
from app.db.models import (
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    DocumentVersion,
    DocumentVersionStatus,
    IngestionJob,
    OutboxEvent,
    Tenant,
    User,
    WorkspaceMembership,
)


def test_managed_document_routes_enforce_workspace_and_user(tmp_path, monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tenant_ids, user_ids = [], []
        try:
            async with factory.begin() as session:
                tenants = [Tenant(name=f"Team {i}", slug=uuid4().hex) for i in range(2)]
                users = [User(issuer="https://example.us.auth0.com/", subject=f"auth0|{uuid4().hex}") for _ in range(2)]
                session.add_all([*tenants, *users])
                await session.flush()
                tenant_ids, user_ids = [item.id for item in tenants], [item.id for item in users]
                docs = [Document(tenant_id=tenant.id, title=f"Doc {i}") for i, tenant in enumerate(tenants)]
                session.add_all([*docs, *(WorkspaceMembership(tenant_id=t.id, user_id=u.id, role="ADMIN")
                                               for t, u in zip(tenants, users, strict=True))])
                session.add(WorkspaceMembership(tenant_id=tenants[0].id, user_id=users[1].id, role="MEMBER"))
                await session.flush()
                versions = [DocumentVersion(tenant_id=t.id, document_id=d.id, version_number=1,
                    status=DocumentVersionStatus.READY, source_object_key=uuid4().hex + ".pdf",
                    original_filename="a.pdf", media_type="application/pdf", content_sha256="a" * 64, size_bytes=1)
                    for t, d in zip(tenants, docs, strict=True)]
                session.add_all(versions)
                await session.flush()
                for doc, version in zip(docs, versions, strict=True):
                    doc.published_version_id = version.id
                session.add_all([DocumentACL(tenant_id=t.id, document_id=d.id, principal_type=DocumentACLPrincipalType.USER,
                    principal_id=u.id, permission=DocumentPermission.WRITE) for t, d, u in zip(tenants, docs, users, strict=True)])
                jobs = [IngestionJob(tenant_id=t.id, document_id=d.id, document_version_id=v.id)
                        for t, d, v in zip(tenants, docs, versions, strict=True)]
                session.add_all(jobs)
                await session.flush()
                doc_ids, job_ids = [d.id for d in docs], [j.id for j in jobs]
                subjects = [u.subject for u in users]

            app = FastAPI()
            for router in (documents_router, jobs_router, search_router):
                app.include_router(router)
            app.state.settings = Settings(_env_file=None, auth_mode="auth0", app_environment="production",
                auth0_domain="example.us.auth0.com", auth0_audience="https://api.example/", auth0_client_id="client",
                auth0_required_scope="rag:access", openai_api_key=SecretStr("test"), local_upload_directory=tmp_path,
                background_processing_enabled=True)
            app.state.database = SimpleNamespace(session_factory=factory)
            app.state.s3_storage = None
            app.state.auth0_verifier = Mock()
            def verify(token):
                if token not in {"valid", "other"}:
                    raise InvalidAccessToken("Invalid access token.")
                return VerifiedIdentity(issuer="https://example.us.auth0.com/", subject=subjects[1 if token == "other" else 0])
            app.state.auth0_verifier.verify.side_effect = verify
            app.state.vector_store = Mock()
            retrieval, answer, provider = Mock(), Mock(), Mock()
            retrieval.retrieve.return_value = []
            answer.answer.return_value = SimpleNamespace(answer=None, citations=[])
            monkeypatch.setattr("app.api.routes.search.build_search_services", lambda *_: (provider, retrieval, answer))
            headers = {"Authorization": "Bearer valid", "X-Workspace-ID": str(tenant_ids[0])}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                assert (await client.get("/documents", headers={"X-API-Key": "local"})).status_code == 401
                assert (await client.get("/documents", headers=headers | {"Authorization": "Bearer bad"})).status_code == 401
                assert (await client.get("/documents", headers={"Authorization": "Bearer valid"})).status_code == 400
                listing = await client.get("/documents", headers=headers)
                assert listing.status_code == 200 and [d["document_id"] for d in listing.json()["documents"]] == [str(doc_ids[0])]
                assert listing.json()["documents"][0]["original_filename"] == "a.pdf"
                assert listing.json()["documents"][0]["status"] == "READY"
                other_headers = headers | {"Authorization": "Bearer other"}
                assert (await client.get("/documents", headers=other_headers)).json()["documents"] == []
                forbidden_upload = await client.post("/documents", headers=other_headers | {
                    "X-Filename": "member.txt", "Content-Type": "text/plain"}, content=b"hello")
                assert forbidden_upload.status_code == 403
                assert (await client.get(f"/documents/{doc_ids[0]}", headers=other_headers)).status_code == 404
                assert (await client.get(f"/documents/{doc_ids[1]}", headers=headers)).status_code == 404
                assert (await client.get(f"/jobs/{job_ids[1]}", headers=headers)).status_code == 404
                assert (await client.post("/search", headers=headers, json={"document_id": str(doc_ids[1]), "query": "a"})).status_code == 404
                assert (await client.post("/search", headers=headers, json={"document_id": str(doc_ids[0]), "query": "a"})).status_code == 200
                wrong_workspace = headers | {"X-Workspace-ID": str(tenant_ids[1])}
                assert (await client.get("/documents", headers=wrong_workspace)).status_code == 403
                upload = await client.post("/documents", headers=headers | {"X-Filename": "a.txt", "Content-Type": "text/plain"},
                                           content=b"hello")
                assert upload.status_code == 202

                class DemoteDuringUpload(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        async with factory.begin() as session:
                            member = await session.scalar(select(WorkspaceMembership).where(
                                WorkspaceMembership.tenant_id == tenant_ids[0], WorkspaceMembership.user_id == user_ids[0]))
                            member.role = "MEMBER"
                        yield b"hello"

                files_before = set(tmp_path.iterdir())
                changed_role_upload = await client.post("/documents", headers=headers | {
                    "X-Filename": "late.txt", "Content-Type": "text/plain"}, content=DemoteDuringUpload())
                assert changed_role_upload.status_code == 403
                assert set(tmp_path.iterdir()) == files_before
                async with factory.begin() as session:
                    grant = await session.scalar(select(DocumentACL).where(DocumentACL.document_id == UUID(upload.json()["document_id"])))
                    assert grant.principal_id == user_ids[0] and grant.permission is DocumentPermission.ADMIN
                    membership = await session.scalar(select(WorkspaceMembership).where(
                        WorkspaceMembership.tenant_id == tenant_ids[0], WorkspaceMembership.user_id == user_ids[0]))
                    membership.is_active = False
                assert (await client.get(f"/documents/{doc_ids[0]}", headers=headers)).status_code == 403
                assert (await client.get(f"/jobs/{job_ids[0]}", headers=headers)).status_code == 403
        finally:
            if tenant_ids:
                async with factory.begin() as session:
                    await session.execute(delete(OutboxEvent).where(OutboxEvent.tenant_id.in_(tenant_ids)))
                    await session.execute(delete(IngestionJob).where(IngestionJob.tenant_id.in_(tenant_ids)))
                    await session.execute(delete(DocumentACL).where(DocumentACL.tenant_id.in_(tenant_ids)))
                    await session.execute(update(Document).where(Document.tenant_id.in_(tenant_ids)).values(published_version_id=None))
                    await session.execute(delete(DocumentVersion).where(DocumentVersion.tenant_id.in_(tenant_ids)))
                    await session.execute(delete(Document).where(Document.tenant_id.in_(tenant_ids)))
                    await session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.tenant_id.in_(tenant_ids)))
                    await session.execute(delete(User).where(User.id.in_(user_ids)))
                    await session.execute(delete(Tenant).where(Tenant.id.in_(tenant_ids)))
            await engine.dispose()

    asyncio.run(check())

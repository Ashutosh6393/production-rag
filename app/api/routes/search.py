import asyncio
import hmac
import logging
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from openai import OpenAI, OpenAIError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import exists, select, tuple_
from sqlalchemy.exc import SQLAlchemyError

from app.answering.exceptions import AnswerProviderError
from app.answering.openai import OpenAIAnswerProvider
from app.answering.service import AnswerService
from app.api.access import readable_documents
from app.api.identity import verified_workspace
from app.config import Settings
from app.db.models.chunk import Chunk
from app.db.models.document import Document
from app.db.models.document_acl import DocumentACL
from app.db.models.document_version import DocumentVersion
from app.db.models.enums import DocumentACLPrincipalType, DocumentPermission, DocumentVersionStatus
from app.db.models.tenant import Tenant
from app.ingestion.embeddings.batching import TokenBatcher
from app.ingestion.embeddings.exceptions import EmbeddingProviderError
from app.ingestion.embeddings.provider import OpenAIEmbeddingProvider
from app.ingestion.embeddings.service import EmbeddingService
from app.monitoring import report_search_time
from app.retrieval.fusion import RankedPassage, reciprocal_rank_fusion
from app.retrieval.lexical import search_lexical
from app.retrieval.query_rewrite import rewrite_query
from app.retrieval.reranking import MAX_CANDIDATES, select_evidence
from app.retrieval.service import RetrievalService
from app.vector_store.base import VectorStore
from app.vector_store.exceptions import VectorStoreError
from app.vector_store.schemas import VectorSearchResult

router = APIRouter()
logger = logging.getLogger(__name__)


class WorkspaceSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)

    @field_validator("query")
    @classmethod
    def reject_blank_query(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query cannot be blank")
        return value.strip()


class SearchRequest(WorkspaceSearchRequest):
    document_id: UUID
    limit: int = Field(default=5, ge=1, le=5)


class SearchResponse(BaseModel):
    document_id: UUID
    version_id: UUID
    answer: str | None
    citations: list[dict[str, object]]


class WorkspaceSearchResponse(BaseModel):
    status: Literal["answered", "no_evidence", "no_readable_documents"]
    answer: str | None = None
    citations: list[dict[str, object]] = Field(default_factory=list)


def build_search_services(settings: Settings, vector_store: VectorStore):
    """Build one request's OpenAI-backed search services."""
    api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
    client = OpenAI(api_key=api_key, timeout=30.0, max_retries=0)
    embeddings = EmbeddingService(OpenAIEmbeddingProvider(client=client), TokenBatcher())
    return client, RetrievalService(embeddings, vector_store), AnswerService(OpenAIAnswerProvider(client))


async def _readable_versions(request: Request, x_api_key: str):
    settings: Settings = request.app.state.settings
    if settings.auth_mode == "auth0":
        context = await verified_workspace(request)
        allowed = readable_documents(tenant_id=context.tenant_id, user_id=context.user_id).with_only_columns(Document.id)
        statement = (select(DocumentVersion).join(Document, Document.id == DocumentVersion.document_id)
            .where(Document.id.in_(allowed),
                   Document.published_version_id == DocumentVersion.id,
                   DocumentVersion.tenant_id == Document.tenant_id, DocumentVersion.status == DocumentVersionStatus.READY))
    else:
        expected_key = settings.local_api_key.get_secret_value() if settings.local_api_key else ""
        if not expected_key.strip() or not hmac.compare_digest(x_api_key.encode(), expected_key.encode()):
            raise HTTPException(status_code=401, detail="Invalid API key.")

        acl = exists(
            select(DocumentACL.id).where(
                DocumentACL.tenant_id == Document.tenant_id,
                DocumentACL.document_id == Document.id,
                DocumentACL.principal_type == DocumentACLPrincipalType.USER,
                DocumentACL.principal_id == settings.local_principal_id,
                DocumentACL.permission.in_((DocumentPermission.READ, DocumentPermission.ADMIN)),
            )
        )
        statement = (
            select(DocumentVersion)
            .join(Document, Document.id == DocumentVersion.document_id)
            .join(Tenant, Tenant.id == Document.tenant_id)
            .where(
                Tenant.slug == "local",
                Tenant.is_active.is_(True),
                Document.archived_at.is_(None),
                Document.published_version_id == DocumentVersion.id,
                DocumentVersion.tenant_id == Tenant.id,
                DocumentVersion.status == DocumentVersionStatus.READY,
                acl,
            )
        )
    return statement


@router.post("/search", response_model=SearchResponse)
async def search_document(
    body: SearchRequest, request: Request, x_api_key: Annotated[str, Header()] = "",
) -> SearchResponse:
    settings: Settings = request.app.state.settings
    started = perf_counter()
    statement = (await _readable_versions(request, x_api_key)).where(Document.id == body.document_id)
    client = None
    try:
        try:
            async with request.app.state.database.session_factory.begin() as session:
                version = await session.scalar(statement)
        except SQLAlchemyError as error:
            logger.warning("Search access lookup failed: %s", type(error).__name__)
            raise HTTPException(status_code=503, detail="Search is temporarily unavailable.") from None
        if version is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        if settings.openai_api_key is None:
            raise HTTPException(status_code=503, detail="OpenAI is not configured.")
        client, retrieval, answer_service = build_search_services(settings, request.app.state.vector_store)
        evidence = await asyncio.to_thread(
            retrieval.retrieve,
            body.query,
            tenant_id=str(version.tenant_id),
            document_id=str(version.document_id),
            version_id=str(version.search_write_id or version.id),
            limit=body.limit,
        )
        result = await asyncio.to_thread(answer_service.answer, body.query, evidence)
        return SearchResponse(
            document_id=version.document_id,
            version_id=version.id,
            answer=result.answer,
            citations=[item.model_dump(mode="json") for item in result.citations],
        )
    except HTTPException:
        raise
    except (AnswerProviderError, EmbeddingProviderError, OpenAIError, VectorStoreError) as error:
        logger.warning("Search failed for document %s: %s", body.document_id, type(error).__name__)
        raise HTTPException(status_code=503, detail="Search is temporarily unavailable.") from None
    finally:
        report_search_time(scope="document", seconds=perf_counter() - started,
                           threshold=settings.monitor_slow_search_seconds)
        if client is not None:
            client.close()


async def _workspace_versions(factory, statement) -> dict[str, DocumentVersion]:
    async with factory() as session:
        return {str(version.document_id): version for version in await session.scalars(statement)}


def _search_version(version: DocumentVersion) -> str:
    return str(version.search_write_id or version.id)


async def _current_evidence(factory, statement, versions, hits):
    """Load trusted passage text and check grants at the same database snapshot."""
    keys = [(versions[hit.document_id].id, hit.chunk_id) for hit in hits if hit.document_id in versions]
    if not keys:
        return {}
    allowed = statement.with_only_columns(
        DocumentVersion.id, DocumentVersion.search_write_id, DocumentVersion.tenant_id,
    ).subquery()
    query = select(Chunk, allowed.c.search_write_id).join(
        allowed, (allowed.c.id == Chunk.document_version_id) & (allowed.c.tenant_id == Chunk.tenant_id),
    ).where(tuple_(Chunk.document_version_id, Chunk.chunk_id).in_(keys))
    async with factory() as session:
        rows = (await session.execute(query)).all()
    return {
        (str(chunk.document_id), chunk.chunk_id): chunk
        for chunk, write_id in rows
        if str(write_id or chunk.document_version_id) == _search_version(versions[str(chunk.document_id)])
    }


@router.post("/search/workspace", response_model=WorkspaceSearchResponse)
async def search_workspace(
    body: WorkspaceSearchRequest, request: Request, x_api_key: Annotated[str, Header()] = "",
) -> WorkspaceSearchResponse:
    settings: Settings = request.app.state.settings
    started = perf_counter()
    statement = await _readable_versions(request, x_api_key)
    factory = request.app.state.database.session_factory
    client = None
    search_query = body.query
    try:
        for _ in range(2):
            versions = await _workspace_versions(factory, statement)
            if not versions:
                return WorkspaceSearchResponse(status="no_readable_documents")
            if settings.openai_api_key is None:
                raise HTTPException(status_code=503, detail="OpenAI is not configured.")
            if client is None:
                client, retrieval, answer_service = build_search_services(settings, request.app.state.vector_store)
                if settings.workspace_query_rewrite_enabled:
                    search_query = await asyncio.to_thread(rewrite_query, client, body.query)
            tenant_id = next(iter(versions.values())).tenant_id
            dense = await asyncio.to_thread(
                retrieval.retrieve_workspace, search_query, tenant_id=str(tenant_id),
                allowed_versions={doc_id: _search_version(version) for doc_id, version in versions.items()}, limit=30,
            )
            hits = [RankedPassage(hit.document_id, hit.chunk_id, hit.score) for hit in dense]
            if settings.workspace_search_mode == "hybrid":
                readable = statement.with_only_columns(Document.id, Document.published_version_id)
                async with factory() as session:
                    lexical = await search_lexical(
                        session, readable, tenant_id, [version.id for version in versions.values()],
                        query=search_query, ranker=settings.workspace_lexical_ranker,
                    )
                hits = reciprocal_rank_fusion(hits, lexical)
            if not hits:
                return WorkspaceSearchResponse(status="no_evidence")
            reranker = getattr(request.app.state, "reranker", None)
            candidates = {}
            for hit in hits:
                candidates.setdefault((hit.document_id, hit.chunk_id), hit)
            candidate_limit = MAX_CANDIDATES if reranker is not None else settings.workspace_answer_passage_limit
            shortlist = list(candidates.values())[:candidate_limit]
            chunks = await _current_evidence(factory, statement, versions, shortlist)
            if len(chunks) != len(shortlist):
                continue
            evidence = []
            by_evidence_id = {}
            hit_by_evidence_id = {}
            for index, hit in enumerate(shortlist, 1):
                chunk = chunks[hit.document_id, hit.chunk_id]
                evidence_id = f"passage-{index}"
                by_evidence_id[evidence_id] = chunk
                hit_by_evidence_id[evidence_id] = hit
                evidence.append(VectorSearchResult(document_id=str(chunk.document_id), chunk_id=evidence_id,
                    chunk_index=chunk.chunk_index, text=chunk.text, source_name=chunk.source_name,
                    page_numbers=tuple(chunk.page_numbers), score=hit.score))
            if reranker is not None:
                evidence = (await reranker.order(body.query, evidence)).evidence
            selected = select_evidence(evidence, limit=settings.workspace_answer_passage_limit)
            selected_hits = [hit_by_evidence_id[item.chunk_id] for item in selected]
            if not selected:
                return WorkspaceSearchResponse(status="no_evidence")
            if reranker is not None and len(await _current_evidence(
                factory, statement, versions, selected_hits,
            )) != len(selected_hits):
                continue
            result = await asyncio.to_thread(answer_service.answer, body.query, selected)
            # Even an uncited passage may have influenced the prose.
            if len(await _current_evidence(factory, statement, versions, selected_hits)) != len(selected_hits):
                continue
            citations = []
            for citation in result.citations:
                chunk = by_evidence_id[citation.chunk_id]
                citations.append(citation.model_dump(mode="json") | {
                    "chunk_id": chunk.chunk_id, "version_id": str(chunk.document_version_id),
                })
            return WorkspaceSearchResponse(status="answered" if result.answer else "no_evidence",
                                           answer=result.answer, citations=citations)
        raise HTTPException(status_code=503, detail="Document access changed. Please try again.")
    except (SQLAlchemyError, AnswerProviderError, EmbeddingProviderError, OpenAIError, VectorStoreError) as error:
        logger.warning("Workspace search failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Search is temporarily unavailable.") from None
    finally:
        report_search_time(scope="workspace", seconds=perf_counter() - started,
                           threshold=settings.monitor_slow_search_seconds)
        if client is not None:
            client.close()

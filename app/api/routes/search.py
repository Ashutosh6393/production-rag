import asyncio
import hmac
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from openai import OpenAI, OpenAIError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import exists, select
from sqlalchemy.exc import SQLAlchemyError

from app.answering.exceptions import AnswerProviderError
from app.answering.openai import OpenAIAnswerProvider
from app.answering.service import AnswerService
from app.api.access import readable_documents
from app.api.identity import verified_workspace
from app.config import Settings
from app.db.models.document import Document
from app.db.models.document_acl import DocumentACL
from app.db.models.document_version import DocumentVersion
from app.db.models.enums import DocumentACLPrincipalType, DocumentPermission, DocumentVersionStatus
from app.db.models.tenant import Tenant
from app.ingestion.embeddings.batching import TokenBatcher
from app.ingestion.embeddings.exceptions import EmbeddingProviderError
from app.ingestion.embeddings.provider import OpenAIEmbeddingProvider
from app.ingestion.embeddings.service import EmbeddingService
from app.retrieval.service import RetrievalService
from app.vector_store.base import VectorStore
from app.vector_store.exceptions import VectorStoreError

router = APIRouter()
logger = logging.getLogger(__name__)


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=5)

    @field_validator("query")
    @classmethod
    def reject_blank_query(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query cannot be blank")
        return value.strip()


class SearchResponse(BaseModel):
    document_id: UUID
    version_id: UUID
    answer: str | None
    citations: list[dict[str, object]]


def build_search_services(settings: Settings, vector_store: VectorStore):
    """Build one request's OpenAI-backed search services."""
    api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
    client = OpenAI(api_key=api_key, timeout=30.0, max_retries=0)
    embeddings = EmbeddingService(OpenAIEmbeddingProvider(client=client), TokenBatcher())
    return client, RetrievalService(embeddings, vector_store), AnswerService(OpenAIAnswerProvider(client))


@router.post("/search", response_model=SearchResponse)
async def search_document(
    body: SearchRequest,
    request: Request,
    x_api_key: Annotated[str, Header()] = "",
) -> SearchResponse:
    settings: Settings = request.app.state.settings
    if settings.auth_mode == "auth0":
        context = await verified_workspace(request)
        allowed = readable_documents(tenant_id=context.tenant_id, user_id=context.user_id).with_only_columns(Document.id)
        statement = (select(DocumentVersion).join(Document, Document.id == DocumentVersion.document_id)
            .where(Document.id == body.document_id, Document.id.in_(allowed),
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
                Document.id == body.document_id,
                Tenant.slug == "local",
                Tenant.is_active.is_(True),
                Document.archived_at.is_(None),
                Document.published_version_id == DocumentVersion.id,
                DocumentVersion.tenant_id == Tenant.id,
                DocumentVersion.status == DocumentVersionStatus.READY,
                acl,
            )
        )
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

    client = None
    try:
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
        if client is not None:
            client.close()

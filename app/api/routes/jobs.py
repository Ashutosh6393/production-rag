import hmac
import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import exists, select
from sqlalchemy.exc import SQLAlchemyError

from app.api.access import readable_documents
from app.api.identity import verified_workspace
from app.config import Settings
from app.db.models import (
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    IngestionJob,
    IngestionJobStatus,
    Tenant,
)

router = APIRouter()
logger = logging.getLogger(__name__)


class JobStatusResponse(BaseModel):
    job_id: UUID
    document_id: UUID
    version_id: UUID
    status: str
    attempt_count: int
    max_attempts: int
    error_code: str | None
    retry_at: datetime | None


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def job_status(job_id: UUID, request: Request, x_api_key: Annotated[str, Header()] = "") -> JobStatusResponse:
    settings: Settings = request.app.state.settings
    if settings.auth_mode == "auth0":
        context = await verified_workspace(request)
        allowed = readable_documents(tenant_id=context.tenant_id, user_id=context.user_id).with_only_columns(Document.id)
        statement = (select(IngestionJob)
            .join(Document, (Document.id == IngestionJob.document_id) & (Document.tenant_id == IngestionJob.tenant_id))
            .where(IngestionJob.id == job_id, Document.id.in_(allowed)))
    else:
        expected_key = settings.local_api_key.get_secret_value() if settings.local_api_key else ""
        if not expected_key.strip() or not hmac.compare_digest(x_api_key.encode(), expected_key.encode()):
            raise HTTPException(status_code=401, detail="Invalid API key.")

        acl = exists(select(DocumentACL.id).where(
            DocumentACL.tenant_id == Document.tenant_id,
            DocumentACL.document_id == Document.id,
            DocumentACL.principal_type == DocumentACLPrincipalType.USER,
            DocumentACL.principal_id == settings.local_principal_id,
            DocumentACL.permission.in_((DocumentPermission.READ, DocumentPermission.ADMIN)),
        ))
        statement = (
            select(IngestionJob)
            .join(Document, (Document.id == IngestionJob.document_id) & (Document.tenant_id == IngestionJob.tenant_id))
            .join(Tenant, Tenant.id == Document.tenant_id)
            .where(
                IngestionJob.id == job_id,
                Tenant.slug == "local",
                Tenant.is_active.is_(True),
                Document.archived_at.is_(None),
                acl,
            )
        )
    try:
        async with request.app.state.database.session_factory.begin() as session:
            job = await session.scalar(statement)
    except SQLAlchemyError as error:
        logger.warning("Job lookup failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Job status is temporarily unavailable.") from None
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    retrying = job.status is IngestionJobStatus.PENDING and job.last_error_code == "DOWNLOAD_FAILED"
    failure = job.status is IngestionJobStatus.FAILED and job.last_error_code in {
        "DOWNLOAD_FAILED", "PROCESSING_FAILED", "WORKER_LOST",
    }
    return JobStatusResponse(job_id=job.id, document_id=job.document_id, version_id=job.document_version_id,
                             status=job.status.value, attempt_count=job.attempt_count, max_attempts=job.max_attempts,
                             error_code=job.last_error_code if retrying or failure else None,
                             retry_at=job.available_at if retrying else None)

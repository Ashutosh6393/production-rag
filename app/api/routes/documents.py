import asyncio
import codecs
import hashlib
import hmac
import logging
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.access import active_membership, readable_documents
from app.api.identity import WorkspaceContext, verified_workspace
from app.config import Settings
from app.db.jobs import cancel_pending_document_jobs, enqueue_document
from app.db.lifecycle import DocumentLifecycleError, DocumentLifecycleService
from app.db.models.document import Document
from app.db.models.document_acl import DocumentACL
from app.db.models.document_version import DocumentVersion
from app.db.models.enums import DocumentACLPrincipalType, DocumentPermission, DocumentVersionStatus, IngestionJobStatus
from app.db.models.ingestion_job import IngestionJob
from app.db.models.tenant import Tenant
from app.ingestion.detector import DocumentFormatDetector
from app.ingestion.embeddings.exceptions import EmbeddingProviderError
from app.ingestion.exceptions import InvalidDocumentError
from app.ingestion.parsers.docx import DOCXParser

router = APIRouter()
logger = logging.getLogger(__name__)
_PLACEHOLDER_KEYS = {"change-me", "changeme", "your-api-key", "local-dev-only"}
_DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class DocumentVersionResponse(BaseModel):
    version_id: UUID
    version_number: int
    status: str
    original_filename: str | None


class DocumentStatusResponse(BaseModel):
    document_id: UUID
    title: str
    published_version_id: UUID | None
    latest_version: DocumentVersionResponse | None


class DocumentListItem(BaseModel):
    document_id: UUID
    title: str
    published_version_id: UUID | None
    original_filename: str | None = None
    published_filename: str | None = None
    status: str | None = None


class DocumentListResponse(BaseModel):
    documents: list[DocumentListItem]
    next_after: UUID | None


def require_local_api_key(settings: Settings) -> str:
    key = settings.local_api_key.get_secret_value() if settings.local_api_key is not None else ""
    if not key.strip() or key.strip().lower() in _PLACEHOLDER_KEYS:
        raise RuntimeError("LOCAL_API_KEY must be set to a non-empty, non-placeholder value.")
    return key


def _readable_documents(settings: Settings):
    acl = exists(select(DocumentACL.id).where(
        DocumentACL.tenant_id == Document.tenant_id,
        DocumentACL.document_id == Document.id,
        DocumentACL.principal_type == DocumentACLPrincipalType.USER,
        DocumentACL.principal_id == settings.local_principal_id,
        DocumentACL.permission.in_((DocumentPermission.READ, DocumentPermission.ADMIN)),
    ))
    return select(Document).join(Tenant, Tenant.id == Document.tenant_id).where(
        Tenant.slug == "local",
        Tenant.is_active.is_(True),
        Document.archived_at.is_(None),
        acl,
    )


def _manageable_documents(settings: Settings):
    acl = exists(select(DocumentACL.id).where(
        DocumentACL.tenant_id == Document.tenant_id,
        DocumentACL.document_id == Document.id,
        DocumentACL.principal_type == DocumentACLPrincipalType.USER,
        DocumentACL.principal_id == settings.local_principal_id,
        DocumentACL.permission == DocumentPermission.ADMIN,
    ))
    return select(Document).join(Tenant, Tenant.id == Document.tenant_id).where(
        Tenant.slug == "local", Tenant.is_active.is_(True), acl,
    )


@router.get("/documents", response_model=DocumentListResponse, response_model_exclude_unset=True)
async def list_documents(
    request: Request, x_api_key: str = Header(default=""), limit: int = Query(default=25, ge=1, le=100),
    after: UUID | None = None,
) -> DocumentListResponse:
    settings: Settings = request.app.state.settings
    if settings.auth_mode == "auth0":
        context = await verified_workspace(request)
        statement = readable_documents(tenant_id=context.tenant_id, user_id=context.user_id)
    else:
        if not hmac.compare_digest(x_api_key.encode("utf-8"), require_local_api_key(settings).encode("utf-8")):
            raise HTTPException(status_code=401, detail="Invalid API key.")
        statement = _readable_documents(settings)
    if after is not None:
        statement = statement.where(Document.id > after)
    try:
        async with request.app.state.database.session_factory.begin() as session:
            rows = list(await session.scalars(statement.order_by(Document.id).limit(limit + 1)))
            page = rows[:limit]
            versions = []
            if page:
                ranked = (select(DocumentVersion.id, func.row_number().over(
                    partition_by=DocumentVersion.document_id, order_by=DocumentVersion.version_number.desc()).label("rank"))
                    .where(DocumentVersion.tenant_id == page[0].tenant_id,
                           DocumentVersion.document_id.in_([item.id for item in page])).subquery())
                published_ids = [item.published_version_id for item in page if item.published_version_id is not None]
                versions = list(await session.scalars(
                    select(DocumentVersion).join(ranked, ranked.c.id == DocumentVersion.id)
                    .where(or_(ranked.c.rank == 1, DocumentVersion.id.in_(published_ids)))
                    .order_by(ranked.c.rank.desc())
                ))
    except SQLAlchemyError as error:
        logger.warning("Document list failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Document list is temporarily unavailable.") from None
    latest = {version.document_id: version for version in versions}
    filenames = {version.id: version.original_filename for version in versions if version.id is not None}
    return DocumentListResponse(
        documents=[DocumentListItem(document_id=row.id, title=row.title, published_version_id=row.published_version_id,
                     original_filename=latest[row.id].original_filename if row.id in latest else None,
                     status=latest[row.id].status.value if row.id in latest else None,
                     **({"published_filename": filenames[row.published_version_id]}
                        if row.published_version_id in filenames else {}))
                   for row in page],
        next_after=page[-1].id if len(rows) > limit else None,
    )


@router.get("/documents/{document_id}", response_model=DocumentStatusResponse)
async def document_status(
    document_id: UUID, request: Request, x_api_key: str = Header(default="")
) -> DocumentStatusResponse:
    settings: Settings = request.app.state.settings
    if settings.auth_mode == "auth0":
        context = await verified_workspace(request)
        statement = readable_documents(tenant_id=context.tenant_id, user_id=context.user_id)
    else:
        expected_key = require_local_api_key(settings)
        if not hmac.compare_digest(x_api_key.encode("utf-8"), expected_key.encode("utf-8")):
            raise HTTPException(status_code=401, detail="Invalid API key.")
        statement = _readable_documents(settings)
    statement = statement.where(Document.id == document_id)
    try:
        async with request.app.state.database.session_factory.begin() as session:
            document = await session.scalar(statement)
            if document is None:
                raise HTTPException(status_code=404, detail="Document not found.")
            latest = await session.scalar(
                select(DocumentVersion).where(
                    DocumentVersion.tenant_id == document.tenant_id,
                    DocumentVersion.document_id == document.id,
                ).order_by(DocumentVersion.version_number.desc()).limit(1)
            )
    except SQLAlchemyError as error:
        logger.warning("Document lookup failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Document status is temporarily unavailable.") from None

    version = None if latest is None else DocumentVersionResponse(
        version_id=latest.id, version_number=latest.version_number, status=latest.status.value,
        original_filename=latest.original_filename,
    )
    return DocumentStatusResponse(document_id=document.id, title=document.title,
                                  published_version_id=document.published_version_id, latest_version=version)


@router.delete("/documents/{document_id}", status_code=202)
async def archive_document(document_id: UUID, request: Request, x_api_key: str = Header(default="")) -> Response:
    """Hide a document now; the worker removes its stored data after active work ends."""
    settings: Settings = request.app.state.settings
    context = None
    if settings.auth_mode == "auth0":
        context = await verified_workspace(request)
    else:
        expected_key = require_local_api_key(settings)
        if not hmac.compare_digest(x_api_key.encode("utf-8"), expected_key.encode("utf-8")):
            raise HTTPException(status_code=401, detail="Invalid API key.")

    try:
        async with request.app.state.database.session_factory.begin() as session:
            if context is None:
                statement = _manageable_documents(settings)
            else:
                tenant = await session.scalar(
                    select(Tenant).where(Tenant.id == context.tenant_id, Tenant.is_active.is_(True)).with_for_update()
                )
                member = await active_membership(session, tenant_id=context.tenant_id, user_id=context.user_id)
                if tenant is None or member is None or member.role != "ADMIN":
                    raise HTTPException(status_code=403, detail="Workspace access denied.")
                acl = exists(select(DocumentACL.id).where(
                    DocumentACL.tenant_id == Document.tenant_id,
                    DocumentACL.document_id == Document.id,
                    DocumentACL.principal_type == DocumentACLPrincipalType.USER,
                    DocumentACL.principal_id == context.user_id,
                    DocumentACL.permission.in_((DocumentPermission.READ, DocumentPermission.ADMIN)),
                ))
                statement = select(Document).where(Document.tenant_id == context.tenant_id, acl)
            document = await session.scalar(
                statement.where(Document.id == document_id).with_for_update()
            )
            if document is None:
                raise HTTPException(status_code=404, detail="Document not found.")
            if document.archived_at is None:
                document.archived_at = func.clock_timestamp()
                await cancel_pending_document_jobs(session, tenant_id=document.tenant_id, document_id=document.id)
    except SQLAlchemyError:
        logger.warning("Document archive failed: %s", document_id)
        raise HTTPException(status_code=503, detail="Document is temporarily unavailable.") from None
    return Response(status_code=202)


@router.post("/documents", status_code=201, response_model=None)
async def upload_document(
    request: Request,
    x_api_key: str = Header(default=""),
    x_filename: str = Header(default=""),
) -> dict[str, str | int] | JSONResponse:
    return await _upload_document(request, x_api_key, x_filename)


@router.post("/documents/{document_id}/versions", status_code=201, response_model=None)
async def replace_document(
    document_id: UUID, request: Request, x_api_key: str = Header(default=""), x_filename: str = Header(default=""),
) -> dict[str, str | int] | JSONResponse:
    return await _upload_document(request, x_api_key, x_filename, replacement_id=document_id)


async def _editable_document(
    session: AsyncSession, settings: Settings, context: WorkspaceContext | None, document_id: UUID,
) -> Document:
    if context is None:
        statement = _manageable_documents(settings)
    else:
        tenant = await session.scalar(
            select(Tenant).where(Tenant.id == context.tenant_id, Tenant.is_active.is_(True)).with_for_update()
        )
        member = await active_membership(session, tenant_id=context.tenant_id, user_id=context.user_id)
        if tenant is None or member is None or member.role != "ADMIN":
            raise HTTPException(status_code=403, detail="Workspace access denied.")
        grant = exists(select(DocumentACL.id).where(
            DocumentACL.tenant_id == Document.tenant_id,
            DocumentACL.document_id == Document.id,
            DocumentACL.principal_type == DocumentACLPrincipalType.USER,
            DocumentACL.principal_id == context.user_id,
            DocumentACL.permission == DocumentPermission.ADMIN,
        ))
        statement = select(Document).where(Document.tenant_id == context.tenant_id, grant)
    document = await session.scalar(
        statement.where(Document.id == document_id, Document.archived_at.is_(None)).with_for_update(of=Document)
    )
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    return document


async def _idle_latest_version(session: AsyncSession, document: Document) -> DocumentVersion | None:
    latest = await session.scalar(select(DocumentVersion).where(
        DocumentVersion.tenant_id == document.tenant_id, DocumentVersion.document_id == document.id,
    ).order_by(DocumentVersion.version_number.desc()).limit(1))
    active_job = select(IngestionJob.id).where(
        IngestionJob.tenant_id == document.tenant_id,
        IngestionJob.document_id == document.id,
        IngestionJob.status.in_((IngestionJobStatus.PENDING, IngestionJobStatus.RUNNING)),
    )
    if (latest is not None and latest.status in (
        DocumentVersionStatus.UPLOADING, DocumentVersionStatus.QUEUED,
        DocumentVersionStatus.PROCESSING, DocumentVersionStatus.INDEXING,
    )) or await session.scalar(select(active_job.exists())):
        raise HTTPException(status_code=409, detail="An upload is already in progress for this document.")
    return latest


@router.post("/documents/{document_id}/retry", status_code=200, response_model=None)
async def retry_document(
    document_id: UUID, request: Request, x_api_key: str = Header(default=""),
) -> dict[str, str | int] | JSONResponse:
    settings: Settings = request.app.state.settings
    context = None
    if settings.auth_mode == "auth0":
        context = await verified_workspace(request)
    elif not hmac.compare_digest(x_api_key.encode("utf-8"), require_local_api_key(settings).encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid API key.")

    storage = request.app.state.s3_storage
    source_path = None
    storage_key = None
    job = None
    try:
        async with request.app.state.database.session_factory.begin() as session:
            document = await _editable_document(session, settings, context, document_id)
            version = await _idle_latest_version(session, document)
            if version is None or version.status is not DocumentVersionStatus.FAILED:
                raise HTTPException(status_code=409, detail="There is no failed upload to retry.")
            await DocumentLifecycleService().requeue_failed_version(session, document=document, version=version)
            reference = version.source_object_key
            if reference.startswith("s3://"):
                if storage is None:
                    raise ValueError("Missing source storage.")
                storage_key = storage.key_from_reference(reference)
            else:
                root = settings.local_upload_directory.resolve()
                source_path = (root / reference).resolve()
                if source_path.parent != root or not source_path.is_file():
                    raise ValueError("Missing local source.")
            if settings.background_processing_enabled:
                job = await enqueue_document(
                    session, tenant_id=document.tenant_id, document_id=document.id, version_id=version.id, retry=True
                )
    except (DocumentLifecycleError, ValueError, OSError):
        raise HTTPException(status_code=409, detail="The saved file is unavailable. Choose a replacement file.") from None
    except SQLAlchemyError as error:
        logger.warning("Could not retry document %s: %s", document_id, type(error).__name__)
        raise HTTPException(status_code=503, detail="The upload could not be retried.") from None
    return await _finish_upload(request, document, version, job, source_path, storage_key, retry=True)


async def _upload_document(
    request: Request, x_api_key: str, x_filename: str, *, replacement_id: UUID | None = None,
) -> dict[str, str | int] | JSONResponse:
    settings: Settings = request.app.state.settings
    context = None
    if settings.auth_mode == "auth0":
        context = await verified_workspace(request)
        try:
            async with request.app.state.database.session_factory.begin() as session:
                member = await active_membership(session, tenant_id=context.tenant_id, user_id=context.user_id)
                if member is None or member.role != "ADMIN":
                    raise HTTPException(status_code=403, detail="Workspace access denied.")
        except SQLAlchemyError:
            raise HTTPException(status_code=503, detail="Workspace is temporarily unavailable.") from None
    else:
        expected_key = require_local_api_key(settings)
        if not hmac.compare_digest(x_api_key.encode("utf-8"), expected_key.encode("utf-8")):
            raise HTTPException(status_code=401, detail="Invalid API key.")

    media_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].strip().lower()
    suffixes = {"application/pdf": {".pdf"}, "text/plain": {".txt"}, "text/html": {".html", ".htm"},
                _DOCX_TYPE: {".docx"}}
    allowed_suffixes = suffixes.get(media_type)
    if allowed_suffixes is None:
        raise HTTPException(status_code=415, detail="Unsupported Content-Type.")
    if not x_filename or len(x_filename) > 255 or any(char in x_filename for char in ("/", "\\", "\0")):
        raise HTTPException(status_code=422, detail="X-Filename must be a plain filename.")
    original_suffix = Path(x_filename).suffix.lower()
    if original_suffix not in allowed_suffixes:
        raise HTTPException(status_code=415, detail="X-Filename does not match Content-Type.")
    suffix = ".html" if media_type == "text/html" else original_suffix

    content_length = request.headers.get("content-length")
    if content_length is not None and content_length.isdecimal() and int(content_length) > settings.local_max_upload_bytes:
        raise HTTPException(status_code=413, detail="Document exceeds the upload size limit.")

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > settings.local_max_upload_bytes:
            raise HTTPException(status_code=413, detail="Document exceeds the upload size limit.")
    if suffix == ".pdf":
        if not body.startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail="The request body is not a valid PDF.")
        try:
            pdf = pymupdf.open(stream=bytes(body), filetype="pdf")
        except (pymupdf.FileDataError, pymupdf.EmptyFileError):
            raise HTTPException(status_code=400, detail="The request body is not a valid PDF.") from None
        with pdf:
            if not pdf.is_pdf or pdf.needs_pass or pdf.page_count == 0:
                raise HTTPException(status_code=400, detail="The PDF is empty, encrypted, or invalid.")
            if pdf.page_count > settings.local_max_pdf_pages:
                raise HTTPException(status_code=413, detail="PDF exceeds the page limit.")
    elif suffix == ".docx":
        try:
            document = await asyncio.to_thread(DOCXParser().parse_bytes, bytes(body), x_filename)
        except InvalidDocumentError:
            raise HTTPException(status_code=400, detail="The request body is not a valid Word document.") from None
        if not document.full_text.strip():
            raise HTTPException(status_code=400, detail="The Word document contains no text.")
    else:
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(status_code=400, detail="Text must be valid UTF-8.") from None
        if "\x00" in text or not text.strip():
            raise HTTPException(status_code=400, detail="Text must be nonempty and contain no null bytes.")
        if media_type == "text/html":
            preview = codecs.getincrementaldecoder("utf-8")().decode(bytes(body[:1024 * 1024]), final=False)
            if not DocumentFormatDetector._HTML_TAG_PATTERN.search(preview):
                raise HTTPException(status_code=400, detail="The request body is not recognizable HTML.")

    filename = x_filename.strip()
    title = Path(filename).stem.strip()
    if not title:
        raise HTTPException(status_code=422, detail="X-Filename must have a non-empty name.")

    storage = request.app.state.s3_storage
    generated_key = f"{uuid4().hex}{suffix}"
    source_path = None
    if storage is None:
        storage_directory = settings.local_upload_directory.resolve()
        storage_directory.mkdir(parents=True, exist_ok=True)
        source_path = storage_directory / generated_key
        source_path.write_bytes(body)
        source_object_key = generated_key
    else:
        source_object_key = storage.reference(generated_key)
        try:
            await asyncio.to_thread(storage.put, generated_key, bytes(body))
        except Exception as error:  # noqa: BLE001 - Storage errors may contain private details.
            logger.warning("Upload storage failed: %s", type(error).__name__)
            raise HTTPException(status_code=503, detail="Document storage is temporarily unavailable.") from None

    database = request.app.state.database
    lifecycle = DocumentLifecycleService()
    job = None
    transaction_body_complete = False
    try:
        async with database.session_factory.begin() as session:
            if replacement_id is not None:
                document = await _editable_document(session, settings, context, replacement_id)
                await _idle_latest_version(session, document)
            else:
                if context is None:
                    tenant = await session.scalar(select(Tenant).where(Tenant.slug == "local"))
                    if tenant is None:
                        tenant = Tenant(name="Local", slug="local")
                        session.add(tenant)
                        await session.flush()
                else:
                    tenant = await session.scalar(select(Tenant).where(Tenant.id == context.tenant_id,
                        Tenant.is_active.is_(True)).with_for_update())
                    member = await active_membership(session, tenant_id=context.tenant_id, user_id=context.user_id)
                    if tenant is None or member is None or member.role != "ADMIN":
                        raise HTTPException(status_code=403, detail="Workspace access denied.")
                document = Document(tenant_id=tenant.id, title=title)
                session.add(document)
                await session.flush()
                session.add(
                    DocumentACL(
                        tenant_id=tenant.id,
                        document_id=document.id,
                        principal_type=DocumentACLPrincipalType.USER,
                        principal_id=settings.local_principal_id if context is None else context.user_id,
                        permission=DocumentPermission.ADMIN,
                    )
                )
            version = await lifecycle.allocate_version(
                session,
                tenant_id=document.tenant_id,
                document_id=document.id,
            )
            version.original_filename = filename
            version.media_type = media_type
            version.source_object_key = source_object_key
            version.content_sha256 = hashlib.sha256(body).hexdigest()
            version.size_bytes = len(body)
            await lifecycle.transition_version(
                session,
                tenant_id=document.tenant_id,
                version_id=version.id,
                target_status=DocumentVersionStatus.QUEUED,
            )
            if settings.background_processing_enabled:
                job = await enqueue_document(
                    session, tenant_id=document.tenant_id, document_id=document.id, version_id=version.id
                )
            transaction_body_complete = True
    except BaseException:
        # A failed commit reply does not prove the database rolled back.
        if source_path is not None and not transaction_body_complete:
            source_path.unlink(missing_ok=True)
        elif storage is not None and replacement_id is not None and not transaction_body_complete:
            try:
                await asyncio.to_thread(storage.delete, generated_key)
            except Exception as error:  # noqa: BLE001 - Preserve the original upload error if cleanup fails.
                logger.warning("Replacement source cleanup failed: %s", type(error).__name__)
        raise

    return await _finish_upload(request, document, version, job, source_path, generated_key)


async def _finish_upload(
    request: Request, document: Document, version: DocumentVersion, job: IngestionJob | None,
    source_path: Path | None, storage_key: str | None, *, retry: bool = False,
) -> dict[str, str | int] | JSONResponse:
    if job is not None:
        return JSONResponse(
            status_code=202,
            content={
                "document_id": str(document.id),
                "version_id": str(version.id),
                "job_id": str(job.id),
                "status": DocumentVersionStatus.QUEUED.value,
            },
        )

    started = False

    async def process(path: Path) -> None:
        nonlocal started
        started = True
        await request.app.state.document_processor.process_version(
            tenant_id=document.tenant_id,
            document_id=document.id,
            version_id=version.id,
            source_path=path,
            source_name=version.original_filename,
            **({"fresh_search_write": True} if retry else {}),
        )

    try:
        if source_path is not None:
            await process(source_path)
        else:
            await request.app.state.s3_storage.process_materialized(storage_key, process)
    except Exception as error:
        if not started:
            try:
                async with request.app.state.database.session_factory.begin() as session:
                    await DocumentLifecycleService().transition_version(
                        session, tenant_id=document.tenant_id, version_id=version.id,
                        target_status=DocumentVersionStatus.FAILED,
                    )
            except (DocumentLifecycleError, SQLAlchemyError):
                logger.warning("Could not mark document version %s failed", version.id)
            logger.warning("PDF download failed for document version %s: %s", version.id, type(error).__name__)
        elif isinstance(error, EmbeddingProviderError):
            logger.warning("Embedding failed for document version %s: %s", version.id, type(error).__name__)
        else:
            logger.exception("PDF processing failed for document version %s", version.id)
        return JSONResponse(
            status_code=503,
            content={
                "document_id": str(document.id),
                "version_id": str(version.id),
                "status": "FAILED",
            },
        )

    return {
        "document_id": str(document.id),
        "version_id": str(version.id),
        "version_number": version.version_number,
        "title": document.title,
        "status": DocumentVersionStatus.READY.value,
    }

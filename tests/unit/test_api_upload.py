from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

import app.api.app as api_app
from app.config import Settings
from app.db.models.document import Document
from app.db.models.document_acl import DocumentACL
from app.db.models.document_version import DocumentVersion
from app.db.models.enums import DocumentVersionStatus
from app.db.models.tenant import Tenant


class FakeConnection:
    async def execute(self, statement) -> None:
        assert str(statement) == "SELECT 1"


class FakeEngine:
    async def connect(self):
        return FakeConnectionContext()


class FakeConnectionContext:
    async def __aenter__(self):
        return FakeConnection()

    async def __aexit__(self, *_args) -> None:
        pass


class FakeSession:
    def __init__(self, tenant: Tenant | None = None, fail: bool = False) -> None:
        self.tenant = tenant or Tenant(name="Local", slug="local")
        self.tenant.id = self.tenant.id or uuid4()
        self.tenant_exists = tenant is not None or not fail
        self.document: Document | None = None
        self.version: DocumentVersion | None = None
        self.acl_grants: list[DocumentACL] = []
        self.fail = fail

    def in_transaction(self) -> bool:
        return True

    async def scalar(self, statement):
        sql = str(statement)
        if "tenants.slug" in sql:
            return self.tenant if self.tenant_exists else None
        if "max(document_versions.version_number)" in sql:
            return 0
        if "document_versions.tenant_id" in sql and self.version is not None:
            return self.version
        if "documents.tenant_id" in sql and self.document is not None:
            return self.document
        return None

    def add(self, item) -> None:
        if isinstance(item, Tenant):
            self.tenant = item
            self.tenant_exists = True
        elif isinstance(item, DocumentACL):
            self.acl_grants.append(item)
        elif isinstance(item, Document):
            self.document = item
        elif isinstance(item, DocumentVersion):
            self.version = item

    async def flush(self) -> None:
        if self.fail:
            raise SQLAlchemyError("database write failed")
        for item in (self.tenant, self.document, self.version):
            if item is not None and item.id is None:
                item.id = uuid4()


class FakeSessionFactory:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    @asynccontextmanager
    async def begin(self):
        yield self.session


class FakeDatabase:
    def __init__(self, session: FakeSession) -> None:
        self.engine = FakeEngine()
        self.session_factory = FakeSessionFactory(session)

    async def dispose(self) -> None:
        pass


class FakeQdrant:
    def health_check(self) -> bool:
        return True

    def close(self) -> None:
        pass


class FakeDocumentProcessor:
    def __init__(self, session: FakeSession | None = None, error: Exception | None = None) -> None:
        self.session = session
        self.error = error
        self.calls: list[dict] = []

    async def process_version(self, **kwargs) -> None:
        self.calls.append(kwargs)
        if self.error is not None:
            if self.session is not None and self.session.version is not None:
                self.session.version.status = DocumentVersionStatus.FAILED
            raise self.error
        if self.session is not None and self.session.version is not None:
            self.session.version.status = DocumentVersionStatus.READY


def _pdf_bytes(page_count: int = 1) -> bytes:
    document = pymupdf.open()
    for page_number in range(page_count):
        page = document.new_page()
        page.insert_text((72, 72), f"Page {page_number + 1}")
    data = document.tobytes()
    document.close()
    return data


def _client(
    monkeypatch,
    tmp_path: Path,
    *,
    session: FakeSession | None = None,
    raise_server_exceptions: bool = True,
    processor_error: Exception | None = None,
    **settings_overrides,
):
    settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://user:pass@localhost:5432/test",
        local_api_key=SecretStr("test-local-api-key"),
        local_upload_directory=tmp_path,
        **settings_overrides,
    )
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)
    active_session = session or FakeSession()
    processor = FakeDocumentProcessor(active_session, processor_error)
    monkeypatch.setattr(api_app, "DocumentProcessingService", lambda **_kwargs: processor, raising=False)
    monkeypatch.setattr(api_app, "Database", lambda _: FakeDatabase(active_session))
    monkeypatch.setattr(api_app, "QdrantClientManager", lambda _: FakeQdrant())
    return TestClient(api_app.app, raise_server_exceptions=raise_server_exceptions)


def test_valid_pdf_is_saved_and_queued_with_generated_name(monkeypatch, tmp_path) -> None:
    session = FakeSession()
    client = _client(monkeypatch, tmp_path, session=session)
    pdf_bytes = _pdf_bytes()

    with client:
        response = client.post(
            "/documents",
            content=pdf_bytes,
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "quarterly report.pdf",
                "X-API-Key": "test-local-api-key",
            },
        )

    assert response.status_code == 201
    assert response.json()["status"] == "READY"
    assert "source_object_key" not in response.json()
    assert session.document is not None
    assert session.document.title == "quarterly report"
    assert session.version is not None
    assert session.version.original_filename == "quarterly report.pdf"
    assert session.version.status is DocumentVersionStatus.READY
    assert len(session.acl_grants) == 1
    assert session.acl_grants[0].document_id == session.document.id
    assert str(session.acl_grants[0].principal_id) == "00000000-0000-0000-0000-000000000001"
    assert session.acl_grants[0].permission.value == "ADMIN"
    saved_files = list(tmp_path.glob("*.pdf"))
    assert len(saved_files) == 1
    assert saved_files[0].name != "quarterly report.pdf"
    processor = client.app.state.document_processor
    assert len(processor.calls) == 1
    assert processor.calls[0]["tenant_id"] == session.tenant.id
    assert processor.calls[0]["document_id"] == session.document.id
    assert processor.calls[0]["version_id"] == session.version.id
    assert processor.calls[0]["source_path"].read_bytes() == pdf_bytes
    assert processor.calls[0]["source_name"] == "quarterly report.pdf"


def test_upload_creates_the_local_tenant_when_missing(monkeypatch, tmp_path) -> None:
    session = FakeSession()
    session.tenant_exists = False
    client = _client(monkeypatch, tmp_path, session=session)

    with client:
        response = client.post(
            "/documents",
            content=_pdf_bytes(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "report.pdf",
                "X-API-Key": "test-local-api-key",
            },
        )

    assert response.status_code == 201
    assert session.tenant_exists is True
    assert session.tenant.name == "Local"
    assert session.tenant.slug == "local"
    assert session.document.tenant_id == session.tenant.id


def test_valid_text_upload_is_saved_and_processed(monkeypatch, tmp_path):
    session = FakeSession()
    client = _client(monkeypatch, tmp_path, session=session)
    body = b"A manager approves leave."
    with client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": "text/plain; charset=utf-8", "X-Filename": "notes.txt", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 201
    assert session.version.media_type == "text/plain"
    path = client.app.state.document_processor.calls[0]["source_path"]
    assert path.suffix == ".txt" and path.read_bytes() == body


@pytest.mark.parametrize("body", [b"", b"   ", b"invalid\xff", b"has\x00null"])
def test_invalid_text_upload_is_not_saved(monkeypatch, tmp_path, body):
    client = _client(monkeypatch, tmp_path)
    with client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": "text/plain", "X-Filename": "notes.txt", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_text_upload_over_size_limit_is_not_saved(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, local_max_upload_bytes=10)
    with client:
        response = client.post("/documents", content=b"longer than ten bytes", headers={
            "Content-Type": "text/plain", "X-Filename": "notes.txt", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_s3_text_upload_uses_text_key(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock, Mock

    storage = Mock()
    storage.reference.side_effect = lambda key: f"s3://private-documents/{key}"
    monkeypatch.setattr(api_app, "create_s3_storage", Mock(return_value=storage))
    client = _client(monkeypatch, tmp_path, background_processing_enabled=True)
    monkeypatch.setattr("app.api.routes.documents.enqueue_document", AsyncMock(return_value=Mock(id=uuid4())))
    with client:
        response = client.post("/documents", content=b"hello", headers={
            "Content-Type": "text/plain", "X-Filename": "notes.txt", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 202
    assert storage.put.call_args.args[0].endswith(".txt")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("filename", ["notes.html", "notes.htm"])
def test_valid_html_upload_is_saved_and_processed(monkeypatch, tmp_path, filename):
    session = FakeSession()
    client = _client(monkeypatch, tmp_path, session=session)
    body = b"<p>A manager approves leave.</p>"
    with client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": "text/html; charset=utf-8", "X-Filename": filename, "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 201
    assert session.version.original_filename == filename
    assert session.version.media_type == "text/html"
    path = client.app.state.document_processor.calls[0]["source_path"]
    assert path.suffix == ".html" and path.read_bytes() == body


@pytest.mark.parametrize("body", [b"", b"not markup", b"<p>bad\xff</p>", b"<p>bad\x00</p>"])
def test_invalid_html_upload_is_not_saved(monkeypatch, tmp_path, body):
    client = _client(monkeypatch, tmp_path)
    with client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": "text/html", "X-Filename": "notes.html", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_html_upload_over_size_limit_is_not_saved(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, local_max_upload_bytes=10)
    with client:
        response = client.post("/documents", content=b"<p>longer than ten bytes</p>", headers={
            "Content-Type": "text/html", "X-Filename": "notes.html", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_s3_html_upload_uses_html_key(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock, Mock

    storage = Mock()
    storage.reference.side_effect = lambda key: f"s3://private-documents/{key}"
    monkeypatch.setattr(api_app, "create_s3_storage", Mock(return_value=storage))
    monkeypatch.setattr("app.api.routes.documents.enqueue_document", AsyncMock(return_value=Mock(id=uuid4())))
    client = _client(monkeypatch, tmp_path, background_processing_enabled=True)
    with client:
        response = client.post("/documents", content=b"<p>hello</p>", headers={
            "Content-Type": "text/html", "X-Filename": "notes.htm", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 202
    assert storage.put.call_args.args[0].endswith(".html")
    assert list(tmp_path.iterdir()) == []


def _docx_bytes(xml=None):
    import io
    import zipfile

    if xml is None:
        xml = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
               '<w:body><w:p><w:r><w:t>A manager approves leave.</w:t></w:r></w:p></w:body></w:document>')
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", xml)
    return output.getvalue()


_DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def test_valid_docx_upload_is_saved_and_processed(monkeypatch, tmp_path):
    session = FakeSession()
    client = _client(monkeypatch, tmp_path, session=session)
    body = _docx_bytes()
    with client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": _DOCX_TYPE, "X-Filename": "notes.docx", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 201
    assert session.version.media_type == _DOCX_TYPE
    path = client.app.state.document_processor.calls[0]["source_path"]
    assert path.suffix == ".docx" and path.read_bytes() == body


@pytest.mark.parametrize("body", [b"", b"not a zip", _docx_bytes("<broken>"),
                                 _docx_bytes('<!DOCTYPE x [<!ENTITY x "secret">]><x>&x;</x>')])
def test_invalid_docx_upload_is_not_saved(monkeypatch, tmp_path, body):
    client = _client(monkeypatch, tmp_path)
    with client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": _DOCX_TYPE, "X-Filename": "notes.docx", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_docx_upload_rejects_oversized_document_xml(monkeypatch, tmp_path):
    monkeypatch.setattr("app.ingestion.parsers.docx._MAX_DOCUMENT_BYTES", 16)
    client = _client(monkeypatch, tmp_path)
    with client:
        response = client.post("/documents", content=_docx_bytes(), headers={
            "Content-Type": _DOCX_TYPE, "X-Filename": "notes.docx", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_docx_upload_over_size_limit_is_not_saved(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, local_max_upload_bytes=10)
    with client:
        response = client.post("/documents", content=_docx_bytes(), headers={
            "Content-Type": _DOCX_TYPE, "X-Filename": "notes.docx", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_s3_docx_upload_uses_word_key(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock, Mock

    storage = Mock()
    storage.reference.side_effect = lambda key: f"s3://private-documents/{key}"
    monkeypatch.setattr(api_app, "create_s3_storage", Mock(return_value=storage))
    monkeypatch.setattr("app.api.routes.documents.enqueue_document", AsyncMock(return_value=Mock(id=uuid4())))
    client = _client(monkeypatch, tmp_path, background_processing_enabled=True)
    with client:
        response = client.post("/documents", content=_docx_bytes(), headers={
            "Content-Type": _DOCX_TYPE, "X-Filename": "notes.docx", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 202
    assert storage.put.call_args.args[0].endswith(".docx")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("headers", "body", "expected_status"),
    [
        ({"Content-Type": "text/plain", "X-Filename": "doc.pdf"}, b"text", 415),
        ({"Content-Type": "application/pdf", "X-Filename": "doc.txt"}, b"%PDF-1.7", 415),
        ({"Content-Type": "application/pdf", "X-Filename": "doc.pdf"}, b"not a pdf", 400),
        ({"Content-Type": "application/pdf", "X-Filename": "../doc.pdf"}, b"%PDF-1.7", 422),
        ({"Content-Type": "application/pdf", "X-Filename": "doc.pdf"}, b"", 400),
    ],
)
def test_invalid_upload_is_rejected_without_saving(monkeypatch, tmp_path, headers, body, expected_status) -> None:
    client = _client(monkeypatch, tmp_path)
    headers["X-API-Key"] = "test-local-api-key"

    with client:
        response = client.post("/documents", content=body, headers=headers)

    assert response.status_code == expected_status
    assert list(tmp_path.iterdir()) == []


def test_upload_requires_the_configured_api_key(monkeypatch, tmp_path) -> None:
    client = _client(monkeypatch, tmp_path)

    with client:
        response = client.post(
            "/documents",
            content=_pdf_bytes(),
            headers={"Content-Type": "application/pdf", "X-Filename": "doc.pdf"},
        )

    assert response.status_code == 401
    assert list(tmp_path.iterdir()) == []


def test_upload_rejects_a_wrong_api_key(monkeypatch, tmp_path) -> None:
    client = _client(monkeypatch, tmp_path)

    with client:
        response = client.post(
            "/documents",
            content=_pdf_bytes(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "doc.pdf",
                "X-API-Key": "wrong-key",
            },
        )

    assert response.status_code == 401
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("api_key", [None, "", "change-me"])
def test_startup_rejects_missing_or_placeholder_api_key(monkeypatch, tmp_path, api_key) -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://user:pass@localhost:5432/test",
        local_api_key=SecretStr(api_key) if api_key is not None else None,
        local_upload_directory=tmp_path,
    )
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)

    with pytest.raises(RuntimeError, match="LOCAL_API_KEY"), TestClient(api_app.app):
        pass


def test_upload_rejects_body_over_byte_limit(monkeypatch, tmp_path) -> None:
    client = _client(monkeypatch, tmp_path, local_max_upload_bytes=10)

    with client:
        response = client.post(
            "/documents",
            content=_pdf_bytes(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "doc.pdf",
                "X-API-Key": "test-local-api-key",
            },
        )

    assert response.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_upload_rejects_pdf_over_page_limit(monkeypatch, tmp_path) -> None:
    client = _client(monkeypatch, tmp_path, local_max_pdf_pages=1)

    with client:
        response = client.post(
            "/documents",
            content=_pdf_bytes(page_count=2),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "doc.pdf",
                "X-API-Key": "test-local-api-key",
            },
        )

    assert response.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_upload_accepts_pdf_with_more_than_100_pages_by_default(monkeypatch, tmp_path) -> None:
    client = _client(monkeypatch, tmp_path)
    with client:
        response = client.post(
            "/documents",
            content=_pdf_bytes(page_count=101),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "doc.pdf",
                "X-API-Key": "test-local-api-key",
            },
        )

    assert response.status_code == 201


def test_uncertain_commit_keeps_the_saved_pdf(monkeypatch, tmp_path) -> None:
    @asynccontextmanager
    async def lose_commit_reply(factory):
        yield factory.session
        raise SQLAlchemyError("commit reply lost")

    monkeypatch.setattr(FakeSessionFactory, "begin", lose_commit_reply)
    client = _client(monkeypatch, tmp_path, raise_server_exceptions=False)
    body = _pdf_bytes()
    with client:
        response = client.post(
            "/documents",
            content=body,
            headers={"Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key"},
        )
    assert response.status_code == 500
    files = list(tmp_path.glob("*.pdf"))
    assert len(files) == 1
    assert files[0].read_bytes() == body


def test_database_failure_removes_the_saved_pdf(monkeypatch, tmp_path) -> None:
    client = _client(
        monkeypatch,
        tmp_path,
        session=FakeSession(fail=True),
        raise_server_exceptions=False,
    )

    with client:
        response = client.post(
            "/documents",
            content=_pdf_bytes(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "doc.pdf",
                "X-API-Key": "test-local-api-key",
            },
        )

    assert response.status_code == 500
    assert list(tmp_path.iterdir()) == []


def test_processing_failure_returns_failed_version_ids_and_keeps_source(monkeypatch, tmp_path) -> None:
    session = FakeSession()
    client = _client(
        monkeypatch,
        tmp_path,
        session=session,
        processor_error=RuntimeError("embedding provider unavailable"),
        raise_server_exceptions=False,
    )

    with client:
        response = client.post(
            "/documents",
            content=_pdf_bytes(),
            headers={
                "Content-Type": "application/pdf",
                "X-Filename": "doc.pdf",
                "X-API-Key": "test-local-api-key",
            },
        )

    assert response.status_code == 503
    assert response.json() == {
        "document_id": str(session.document.id),
        "version_id": str(session.version.id),
        "status": "FAILED",
    }
    assert session.version.status is DocumentVersionStatus.FAILED
    assert len(list(tmp_path.glob("*.pdf"))) == 1


def test_background_upload_creates_job_without_processing(monkeypatch, tmp_path) -> None:
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.api.routes import documents

    session = FakeSession()
    job_id = uuid4()
    create_job = AsyncMock(return_value=type("Job", (), {"id": job_id})())
    monkeypatch.setattr(documents, "enqueue_document", create_job, raising=False)
    client = _client(monkeypatch, tmp_path, session=session, background_processing_enabled=True)
    with client:
        response = client.post(
            "/documents", content=_pdf_bytes(),
            headers={"Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key"},
        )
    assert response.status_code == 202
    assert response.json() == {
        "document_id": str(session.document.id), "version_id": str(session.version.id),
        "job_id": str(job_id), "status": "QUEUED",
    }
    assert create_job.await_args.args[0] is session
    assert create_job.await_args.kwargs == {
        "tenant_id": session.tenant.id, "document_id": session.document.id, "version_id": session.version.id,
    }
    assert session.version.status is DocumentVersionStatus.QUEUED
    assert len(list(tmp_path.glob("*.pdf"))) == 1
    assert client.app.state.document_processor.calls == []


def test_background_upload_cleans_file_when_job_creation_fails(monkeypatch, tmp_path) -> None:
    from unittest.mock import AsyncMock

    from app.api.routes import documents

    monkeypatch.setattr(documents, "enqueue_document", AsyncMock(side_effect=RuntimeError("failed")), raising=False)
    client = _client(monkeypatch, tmp_path, background_processing_enabled=True, raise_server_exceptions=False)
    with client:
        response = client.post(
            "/documents", content=_pdf_bytes(),
            headers={"Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key"},
        )
    assert response.status_code == 500
    assert list(tmp_path.iterdir()) == []


def test_background_upload_stores_source_in_s3(monkeypatch, tmp_path) -> None:
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from app.api.routes import documents

    session = FakeSession()
    job_id = uuid4()
    create_job = AsyncMock(return_value=type("Job", (), {"id": job_id})())
    monkeypatch.setattr(documents, "enqueue_document", create_job, raising=False)
    storage = Mock()
    storage.reference.side_effect = lambda key: f"s3://private-documents/{key}"
    monkeypatch.setattr(api_app, "create_s3_storage", Mock(return_value=storage), raising=False)
    client = _client(monkeypatch, tmp_path, session=session, background_processing_enabled=True, s3_bucket="private-documents")
    body = _pdf_bytes()
    with client:
        response = client.post("/documents", content=body, headers={
            "Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 202
    assert session.version.source_object_key.startswith("s3://private-documents/")
    storage.put.assert_called_once()
    assert storage.put.call_args.args[1] == body
    assert session.version.source_object_key.endswith(storage.put.call_args.args[0])
    assert list(tmp_path.iterdir()) == []
    storage.close.assert_called_once()


def test_s3_upload_failure_returns_safe_error(monkeypatch, tmp_path) -> None:
    from unittest.mock import Mock

    storage = Mock()
    storage.put.side_effect = RuntimeError("secret backend details")
    monkeypatch.setattr(api_app, "create_s3_storage", Mock(return_value=storage), raising=False)
    client = _client(monkeypatch, tmp_path, s3_bucket="private-documents", raise_server_exceptions=False)
    with client:
        response = client.post("/documents", content=_pdf_bytes(), headers={
            "Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 503
    assert "secret" not in response.text
    assert list(tmp_path.iterdir()) == []


def test_s3_source_is_not_deleted_on_database_failure(monkeypatch, tmp_path) -> None:
    from unittest.mock import Mock

    storage = Mock()
    storage.reference.side_effect = lambda key: f"s3://private-documents/{key}"
    monkeypatch.setattr(api_app, "create_s3_storage", Mock(return_value=storage), raising=False)
    client = _client(monkeypatch, tmp_path, session=FakeSession(fail=True), s3_bucket="private-documents",
                     raise_server_exceptions=False)
    with client:
        response = client.post("/documents", content=_pdf_bytes(), headers={
            "Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 500
    storage.put.assert_called_once()
    storage.delete.assert_not_called()


def test_synchronous_s3_upload_processes_temporary_copy(monkeypatch, tmp_path) -> None:
    from unittest.mock import AsyncMock, Mock

    session = FakeSession()
    storage = Mock()
    storage.reference.side_effect = lambda key: f"s3://private-documents/{key}"
    temporary = tmp_path / "temporary.pdf"

    async def materialize(key, process):
        return await process(temporary)

    storage.process_materialized = AsyncMock(side_effect=materialize)
    monkeypatch.setattr(api_app, "create_s3_storage", Mock(return_value=storage), raising=False)
    client = _client(monkeypatch, tmp_path, session=session, s3_bucket="private-documents")
    with client:
        response = client.post("/documents", content=_pdf_bytes(), headers={
            "Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 201
    assert session.version.source_object_key.startswith("s3://private-documents/")
    assert client.app.state.document_processor.calls[0]["source_path"] == temporary
    storage.process_materialized.assert_awaited_once()
    assert list(tmp_path.iterdir()) == []


def test_synchronous_s3_download_failure_marks_version_failed(monkeypatch, tmp_path) -> None:
    from unittest.mock import AsyncMock, Mock

    session = FakeSession()
    storage = Mock()
    storage.reference.side_effect = lambda key: f"s3://private-documents/{key}"
    storage.process_materialized = AsyncMock(side_effect=RuntimeError("private storage details"))
    monkeypatch.setattr(api_app, "create_s3_storage", Mock(return_value=storage), raising=False)
    client = _client(monkeypatch, tmp_path, session=session, s3_bucket="private-documents", raise_server_exceptions=False)
    with client:
        response = client.post("/documents", content=_pdf_bytes(), headers={
            "Content-Type": "application/pdf", "X-Filename": "report.pdf", "X-API-Key": "test-local-api-key",
        })
    assert response.status_code == 503
    assert "private storage details" not in response.text
    assert session.version.status is DocumentVersionStatus.FAILED
    assert client.app.state.document_processor.calls == []
    storage.delete.assert_not_called()

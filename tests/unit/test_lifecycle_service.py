import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from app.db.lifecycle import DocumentLifecycleError, DocumentLifecycleNotFoundError, DocumentLifecycleService
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.enums import DocumentVersionStatus


class FakeSession:
    def __init__(self, results: list[object], *, active: bool = True) -> None:
        self.results = iter(results)
        self.active = active
        self.statements = []
        self.add = MagicMock()
        self.flush = AsyncMock()
        self.commit = AsyncMock()

    def in_transaction(self) -> bool:
        return self.active

    async def scalar(self, statement):
        self.statements.append(statement)
        return next(self.results)


def make_document(*, archived: bool = False) -> Document:
    return Document(
        id=uuid4(),
        tenant_id=uuid4(),
        title="Guide",
        archived_at=datetime.now(UTC) if archived else None,
    )


def make_version(
    status: DocumentVersionStatus,
    *,
    tenant_id: UUID | None = None,
    document_id: UUID | None = None,
    source_details: bool = True,
) -> DocumentVersion:
    return DocumentVersion(
        id=uuid4(),
        tenant_id=tenant_id or uuid4(),
        document_id=document_id or uuid4(),
        version_number=1,
        status=status,
        original_filename="guide.pdf" if source_details else None,
        media_type="application/pdf" if source_details else None,
        source_object_key="tenant/doc/1.pdf" if source_details else None,
        content_sha256="a" * 64 if source_details else None,
        size_bytes=12 if source_details else None,
    )


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (DocumentVersionStatus.UPLOADING, DocumentVersionStatus.QUEUED),
        (DocumentVersionStatus.UPLOADING, DocumentVersionStatus.FAILED),
        (DocumentVersionStatus.UPLOADING, DocumentVersionStatus.CANCELLED),
        (DocumentVersionStatus.QUEUED, DocumentVersionStatus.PROCESSING),
        (DocumentVersionStatus.QUEUED, DocumentVersionStatus.FAILED),
        (DocumentVersionStatus.QUEUED, DocumentVersionStatus.CANCELLED),
        (DocumentVersionStatus.PROCESSING, DocumentVersionStatus.INDEXING),
        (DocumentVersionStatus.PROCESSING, DocumentVersionStatus.FAILED),
        (DocumentVersionStatus.PROCESSING, DocumentVersionStatus.CANCELLED),
        (DocumentVersionStatus.INDEXING, DocumentVersionStatus.READY),
        (DocumentVersionStatus.INDEXING, DocumentVersionStatus.FAILED),
        (DocumentVersionStatus.INDEXING, DocumentVersionStatus.CANCELLED),
    ],
)
def test_transition_version_allows_defined_status_changes(
    current: DocumentVersionStatus,
    target: DocumentVersionStatus,
) -> None:
    version = make_version(current)
    session = FakeSession([version])

    result = asyncio.run(
        DocumentLifecycleService().transition_version(
            session,
            tenant_id=version.tenant_id,
            version_id=version.id,
            target_status=target,
        )
    )

    assert result is version
    assert version.status is target
    session.flush.assert_awaited_once()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (DocumentVersionStatus.UPLOADING, DocumentVersionStatus.PROCESSING),
        (DocumentVersionStatus.UPLOADING, DocumentVersionStatus.READY),
        (DocumentVersionStatus.QUEUED, DocumentVersionStatus.UPLOADING),
        (DocumentVersionStatus.PROCESSING, DocumentVersionStatus.QUEUED),
        (DocumentVersionStatus.INDEXING, DocumentVersionStatus.PROCESSING),
        (DocumentVersionStatus.READY, DocumentVersionStatus.FAILED),
        (DocumentVersionStatus.FAILED, DocumentVersionStatus.QUEUED),
        (DocumentVersionStatus.CANCELLED, DocumentVersionStatus.PROCESSING),
    ],
)
def test_transition_version_rejects_undefined_status_changes(
    current: DocumentVersionStatus,
    target: DocumentVersionStatus,
) -> None:
    version = make_version(current)
    session = FakeSession([version])

    with pytest.raises(DocumentLifecycleError, match="Cannot change"):
        asyncio.run(
            DocumentLifecycleService().transition_version(
                session,
                tenant_id=version.tenant_id,
                version_id=version.id,
                target_status=target,
            )
        )

    assert version.status is current
    session.flush.assert_not_awaited()


def test_transition_version_requires_upload_details_before_queueing() -> None:
    version = make_version(DocumentVersionStatus.UPLOADING, source_details=False)
    session = FakeSession([version])

    with pytest.raises(DocumentLifecycleError, match="source details"):
        asyncio.run(
            DocumentLifecycleService().transition_version(
                session,
                tenant_id=version.tenant_id,
                version_id=version.id,
                target_status=DocumentVersionStatus.QUEUED,
            )
        )


def test_transition_version_looks_up_within_the_supplied_tenant() -> None:
    version = make_version(DocumentVersionStatus.QUEUED)
    session = FakeSession([version])

    asyncio.run(
        DocumentLifecycleService().transition_version(
            session,
            tenant_id=version.tenant_id,
            version_id=version.id,
            target_status=DocumentVersionStatus.PROCESSING,
        )
    )

    statement = str(session.statements[0]).lower()
    assert "document_versions.tenant_id" in statement
    assert "document_versions.id" in statement


def test_transition_version_rejects_missing_version() -> None:
    session = FakeSession([None])

    with pytest.raises(DocumentLifecycleNotFoundError, match="version was not found"):
        asyncio.run(
            DocumentLifecycleService().transition_version(
                session,
                tenant_id=uuid4(),
                version_id=uuid4(),
                target_status=DocumentVersionStatus.PROCESSING,
            )
        )


def test_transition_version_requires_an_open_transaction() -> None:
    session = FakeSession([], active=False)

    with pytest.raises(DocumentLifecycleError, match="(?i)open a transaction"):
        asyncio.run(
            DocumentLifecycleService().transition_version(
                session,
                tenant_id=uuid4(),
                version_id=uuid4(),
                target_status=DocumentVersionStatus.PROCESSING,
            )
        )

    assert session.statements == []


def test_transition_version_rejects_unknown_target_status() -> None:
    version = make_version(DocumentVersionStatus.UPLOADING)
    session = FakeSession([version])

    with pytest.raises(TypeError, match="target_status"):
        asyncio.run(
            DocumentLifecycleService().transition_version(
                session,
                tenant_id=version.tenant_id,
                version_id=version.id,
                target_status="QUEUED",
            )
        )

    assert session.statements == []


def test_lifecycle_methods_reject_non_uuid_ids() -> None:
    session = FakeSession([])
    service = DocumentLifecycleService()

    with pytest.raises(TypeError, match="tenant_id must be a UUID"):
        asyncio.run(
            service.transition_version(
                session,
                tenant_id="not-a-uuid",
                version_id=uuid4(),
                target_status=DocumentVersionStatus.PROCESSING,
            )
        )

    assert session.statements == []


def test_allocate_version_locks_document_and_increments_its_version_number() -> None:
    document = make_document()
    session = FakeSession([document, 4])

    version = asyncio.run(
        DocumentLifecycleService().allocate_version(
            session,
            tenant_id=document.tenant_id,
            document_id=document.id,
        )
    )

    assert version.document_id == document.id
    assert version.tenant_id == document.tenant_id
    assert version.version_number == 5
    assert version.status is DocumentVersionStatus.UPLOADING
    assert session.statements[0]._for_update_arg is not None
    assert "documents.tenant_id" in str(session.statements[0])
    session.add.assert_called_once_with(version)
    session.flush.assert_awaited_once()
    session.commit.assert_not_awaited()


def test_allocate_version_starts_at_one_for_a_document_without_versions() -> None:
    document = make_document()
    session = FakeSession([document, None])

    version = asyncio.run(
        DocumentLifecycleService().allocate_version(
            session,
            tenant_id=document.tenant_id,
            document_id=document.id,
        )
    )

    assert version.version_number == 1


def test_allocate_version_rejects_a_missing_document() -> None:
    session = FakeSession([None])

    with pytest.raises(DocumentLifecycleNotFoundError, match="document was not found"):
        asyncio.run(
            DocumentLifecycleService().allocate_version(
                session,
                tenant_id=uuid4(),
                document_id=uuid4(),
            )
        )

    session.add.assert_not_called()
    session.flush.assert_not_awaited()


def test_publish_version_sets_only_a_ready_version_for_its_document() -> None:
    document = make_document()
    version = make_version(
        DocumentVersionStatus.READY,
        tenant_id=document.tenant_id,
        document_id=document.id,
    )
    session = FakeSession([document, version])

    result = asyncio.run(
        DocumentLifecycleService().publish_version(
            session,
            tenant_id=document.tenant_id,
            document_id=document.id,
            version_id=version.id,
        )
    )

    assert result is document
    assert document.published_version_id == version.id
    assert session.statements[0]._for_update_arg is not None
    assert "document_versions.tenant_id" in str(session.statements[1])
    assert "document_versions.document_id" in str(session.statements[1])
    session.flush.assert_awaited_once()
    session.commit.assert_not_awaited()


def test_publish_version_rejects_a_version_that_is_not_ready() -> None:
    document = make_document()
    version = make_version(
        DocumentVersionStatus.INDEXING,
        tenant_id=document.tenant_id,
        document_id=document.id,
    )
    session = FakeSession([document, version])

    with pytest.raises(DocumentLifecycleError, match="(?i)only READY versions"):
        asyncio.run(
            DocumentLifecycleService().publish_version(
                session,
                tenant_id=document.tenant_id,
                document_id=document.id,
                version_id=version.id,
            )
        )

    assert document.published_version_id is None
    session.flush.assert_not_awaited()


def test_publish_version_rejects_archived_documents() -> None:
    document = make_document(archived=True)
    session = FakeSession([document])

    with pytest.raises(DocumentLifecycleError, match="archived document"):
        asyncio.run(
            DocumentLifecycleService().publish_version(
                session,
                tenant_id=document.tenant_id,
                document_id=document.id,
                version_id=uuid4(),
            )
        )

    assert len(session.statements) == 1
    session.flush.assert_not_awaited()


def test_publish_version_rejects_missing_document_or_version() -> None:
    missing_document_session = FakeSession([None])
    service = DocumentLifecycleService()

    with pytest.raises(DocumentLifecycleNotFoundError, match="document was not found"):
        asyncio.run(
            service.publish_version(
                missing_document_session,
                tenant_id=uuid4(),
                document_id=uuid4(),
                version_id=uuid4(),
            )
        )

    document = make_document()
    missing_version_session = FakeSession([document, None])
    with pytest.raises(DocumentLifecycleNotFoundError, match="version was not found"):
        asyncio.run(
            service.publish_version(
                missing_version_session,
                tenant_id=document.tenant_id,
                document_id=document.id,
                version_id=uuid4(),
            )
        )


def test_lifecycle_operations_require_a_transaction() -> None:
    service = DocumentLifecycleService()
    document = make_document()

    async def attempt_operations() -> None:
        with pytest.raises(DocumentLifecycleError, match="(?i)open a transaction"):
            await service.allocate_version(
                FakeSession([], active=False), tenant_id=document.tenant_id, document_id=document.id
            )
        with pytest.raises(DocumentLifecycleError, match="(?i)open a transaction"):
            await service.publish_version(
                FakeSession([], active=False),
                tenant_id=document.tenant_id,
                document_id=document.id,
                version_id=uuid4(),
            )

    asyncio.run(attempt_operations())

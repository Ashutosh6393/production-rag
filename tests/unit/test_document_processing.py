import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.db.models.chunk import Chunk
from app.db.models.enums import DocumentVersionStatus
from app.indexing.exceptions import IndexingVerificationError
from app.ingestion.chunking.schemas import DocumentChunk
from app.ingestion.embeddings.schemas import EmbeddedChunk, EmbeddedDocument
from app.ingestion.schemas import ExtractedPage, ExtractionResult, IngestionResult
from app.vector_store.schemas import IndexVerificationResult

TENANT_ID = uuid4()
DOCUMENT_ID = uuid4()
VERSION_ID = uuid4()


class FakeSession:
    def __init__(self, flush_error: Exception | None = None) -> None:
        self.added: list[object] = []
        self.flush_error = flush_error

    def add(self, item: object) -> None:
        self.added.append(item)

    async def flush(self) -> None:
        if self.flush_error is not None:
            raise self.flush_error


class FakeSessionFactory:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    @asynccontextmanager
    async def begin(self):
        yield self.session


class FakeDatabase:
    def __init__(self, session: FakeSession) -> None:
        self.session_factory = FakeSessionFactory(session)


class FakeLifecycle:
    def __init__(self) -> None:
        self.transitions: list[DocumentVersionStatus] = []
        self.published: list[tuple] = []

    async def transition_version(self, _session, *, target_status, **_kwargs):
        self.transitions.append(target_status)
        return SimpleNamespace(search_write_id=None)

    async def publish_version(self, _session, **kwargs):
        self.published.append(kwargs)


class FakeIngestionService:
    def __init__(self, result: IngestionResult | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.sources: list[Path] = []
        self.source_names: list[str | None] = []

    def process(self, source: Path, *, source_name: str | None = None) -> IngestionResult:
        self.sources.append(source)
        self.source_names.append(source_name)
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def _ingestion_result() -> IngestionResult:
    chunks = tuple(
        EmbeddedChunk(
            chunk=DocumentChunk(
                chunk_id=f"chunk-{index}",
                chunk_index=index,
                text=f"Text from page {index + 1}",
                source_name="report.pdf",
                page_numbers=(index + 1,),
                metadata={"source_format": "pdf"},
            ),
            vector=(0.1, 0.2, 0.3),
        )
        for index in range(2)
    )
    return IngestionResult(
        extraction=ExtractionResult(
            source_name="report.pdf",
            source_format="pdf",
            page_count=2,
            pages=(
                ExtractedPage(page_number=1, text="Text from page 1"),
                ExtractedPage(page_number=2, text="Text from page 2"),
            ),
        ),
        embedded_document=EmbeddedDocument(model_name="test-model", chunks=chunks),
    )


def _service(*, ingestion: FakeIngestionService, indexing_error: Exception | None = None, flush_error=None):
    session = FakeSession(flush_error=flush_error)
    database = FakeDatabase(session)
    lifecycle = FakeLifecycle()
    indexer = Mock()
    if indexing_error is not None:
        indexer.index.side_effect = indexing_error
    ingestion_factory = Mock(return_value=ingestion)
    from app.ingestion.processing import DocumentProcessingService

    service = DocumentProcessingService(
        database=database,
        ingestion_factory=ingestion_factory,
        indexing_service=indexer,
        lifecycle_service=lifecycle,
    )
    return service, session, lifecycle, indexer, ingestion_factory


def _process(service) -> None:
    asyncio.run(
        service.process_version(
            tenant_id=TENANT_ID,
            document_id=DOCUMENT_ID,
            version_id=VERSION_ID,
            source_path=Path("private/1.pdf"),
            source_name="report.pdf",
        )
    )


def test_processing_saves_chunks_verifies_version_and_publishes_last() -> None:
    from app.db.models.search_write_attempt import SearchWriteAttempt

    ingestion = FakeIngestionService(result=_ingestion_result())
    service, session, lifecycle, indexer, ingestion_factory = _service(ingestion=ingestion)

    _process(service)

    assert ingestion_factory.call_count == 1
    assert ingestion.sources == [Path("private/1.pdf")]
    assert ingestion.source_names == ["report.pdf"]
    chunks = [item for item in session.added if isinstance(item, Chunk)]
    assert not any(isinstance(item, SearchWriteAttempt) for item in session.added)
    assert [(chunk.chunk_id, chunk.chunk_index, chunk.page_numbers) for chunk in chunks] == [
        ("chunk-0", 0, [1]),
        ("chunk-1", 1, [2]),
    ]
    assert all(chunk.document_version_id == VERSION_ID for chunk in chunks)
    indexer.index.assert_called_once()
    assert indexer.index.call_args.kwargs == {
        "tenant_id": str(TENANT_ID),
        "document_id": str(DOCUMENT_ID),
        "version_id": str(VERSION_ID),
    }
    assert lifecycle.transitions == [
        DocumentVersionStatus.PROCESSING,
        DocumentVersionStatus.INDEXING,
        DocumentVersionStatus.READY,
    ]
    assert len(lifecycle.published) == 1


def test_embedding_failure_marks_version_failed_without_publishing() -> None:
    service, _session, lifecycle, indexer, _factory = _service(
        ingestion=FakeIngestionService(error=RuntimeError("embedding failed")),
    )

    with pytest.raises(RuntimeError, match="embedding failed"):
        _process(service)

    assert lifecycle.transitions == [DocumentVersionStatus.PROCESSING, DocumentVersionStatus.FAILED]
    assert lifecycle.published == []
    indexer.index.assert_not_called()


def test_vector_verification_failure_marks_version_failed_without_publishing() -> None:
    error = IndexingVerificationError(
        IndexVerificationResult(
            expected_chunk_ids=("chunk-0",),
            verified_chunk_ids=(),
            missing_chunk_ids=("chunk-0",),
        )
    )
    service, _session, lifecycle, _indexer, _factory = _service(
        ingestion=FakeIngestionService(result=_ingestion_result()),
        indexing_error=error,
    )

    with pytest.raises(IndexingVerificationError):
        _process(service)

    assert lifecycle.transitions == [
        DocumentVersionStatus.PROCESSING,
        DocumentVersionStatus.INDEXING,
        DocumentVersionStatus.FAILED,
    ]
    assert lifecycle.published == []


def test_chunk_database_failure_marks_version_failed_without_publishing() -> None:
    service, _session, lifecycle, indexer, _factory = _service(
        ingestion=FakeIngestionService(result=_ingestion_result()),
        flush_error=RuntimeError("database write failed"),
    )

    with pytest.raises(RuntimeError, match="database write failed"):
        _process(service)

    assert lifecycle.transitions == [DocumentVersionStatus.PROCESSING, DocumentVersionStatus.FAILED]
    assert lifecycle.published == []
    indexer.index.assert_not_called()


def test_claim_is_checked_before_publishing(monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from app.ingestion.processing import JobClaimLostError

    service, session, lifecycle, _indexer, _factory = _service(
        ingestion=FakeIngestionService(result=_ingestion_result()),
    )
    session.scalar = AsyncMock(side_effect=[object(), object(), None, None])
    with pytest.raises(JobClaimLostError):
        asyncio.run(service.process_version(
            tenant_id=TENANT_ID, document_id=DOCUMENT_ID, version_id=VERSION_ID,
            source_path=Path("private/1.pdf"), claim_job_id=uuid4(), claim_owner="worker",
        ))
    assert lifecycle.published == []
    assert DocumentVersionStatus.READY not in lifecycle.transitions
    assert DocumentVersionStatus.FAILED not in lifecycle.transitions


def test_partial_claim_is_rejected() -> None:
    service, _, lifecycle, _, _ = _service(ingestion=FakeIngestionService(result=_ingestion_result()))
    with pytest.raises(ValueError, match="claim"):
        asyncio.run(service.process_version(
            tenant_id=TENANT_ID, document_id=DOCUMENT_ID, version_id=VERSION_ID,
            source_path=Path("private/1.pdf"), claim_job_id=uuid4(),
        ))
    assert lifecycle.transitions == []


def test_live_claim_allows_publication() -> None:
    from unittest.mock import AsyncMock

    service, session, lifecycle, _, _ = _service(ingestion=FakeIngestionService(result=_ingestion_result()))
    session.scalar = AsyncMock(return_value=object())
    asyncio.run(service.process_version(
        tenant_id=TENANT_ID, document_id=DOCUMENT_ID, version_id=VERSION_ID,
        source_path=Path("private/1.pdf"), claim_job_id=uuid4(), claim_owner="worker",
    ))
    assert len(lifecycle.published) == 1
    assert session.scalar.await_count == 3


def test_claimed_attempt_publishes_its_own_search_id() -> None:
    from unittest.mock import AsyncMock

    service, session, lifecycle, indexer, _ = _service(ingestion=FakeIngestionService(result=_ingestion_result()))
    version = SimpleNamespace(search_write_id=None)
    lifecycle.transition_version = AsyncMock(return_value=version)
    session.scalar = AsyncMock(return_value=object())
    for _ in range(2):
        asyncio.run(service.process_version(
            tenant_id=TENANT_ID, document_id=DOCUMENT_ID, version_id=VERSION_ID,
            source_path=Path("private/1.pdf"), claim_job_id=uuid4(), claim_owner="worker",
        ))
    ids = [call.kwargs["version_id"] for call in indexer.index.call_args_list]
    assert ids[0] != ids[1] and all(value != str(VERSION_ID) for value in ids)
    assert str(version.search_write_id) == ids[-1]


def test_claimed_attempt_is_recorded_before_search_write() -> None:
    from unittest.mock import AsyncMock

    from app.db.models.search_write_attempt import SearchWriteAttempt

    service, session, _lifecycle, indexer, _ = _service(ingestion=FakeIngestionService(result=_ingestion_result()))
    session.scalar = AsyncMock(return_value=object())
    job_id = uuid4()

    def check_record(*_args, **kwargs):
        attempts = [item for item in session.added if isinstance(item, SearchWriteAttempt)]
        assert len(attempts) == 1
        attempt = attempts[0]
        assert str(attempt.id) == kwargs["version_id"]
        assert (attempt.tenant_id, attempt.document_id, attempt.document_version_id) == (TENANT_ID, DOCUMENT_ID, VERSION_ID)
        assert (attempt.job_id, attempt.owner) == (job_id, "worker")
        raise RuntimeError("write failed")

    indexer.index.side_effect = check_record
    with pytest.raises(RuntimeError, match="write failed"):
        asyncio.run(service.process_version(
            tenant_id=TENANT_ID, document_id=DOCUMENT_ID, version_id=VERSION_ID,
            source_path=Path("private/1.pdf"), claim_job_id=job_id, claim_owner="worker",
        ))


def test_lost_claim_does_not_mark_failed_after_processing_error() -> None:
    from unittest.mock import AsyncMock

    service, session, lifecycle, _, _ = _service(ingestion=FakeIngestionService(error=RuntimeError("provider failed")))
    session.scalar = AsyncMock(side_effect=[object(), None])
    with pytest.raises(RuntimeError, match="provider failed"):
        asyncio.run(service.process_version(
            tenant_id=TENANT_ID, document_id=DOCUMENT_ID, version_id=VERSION_ID,
            source_path=Path("private/1.pdf"), claim_job_id=uuid4(), claim_owner="worker",
        ))
    assert lifecycle.transitions == [DocumentVersionStatus.PROCESSING]
    assert lifecycle.published == []

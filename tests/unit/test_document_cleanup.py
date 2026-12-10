import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.db.models import Document, DocumentVersion, DocumentVersionStatus
from app.workers.document_cleanup import cleanup_one


class Session:
    def __init__(self, document, versions):
        self.document = document
        self.versions = versions
        self.executed = []

    async def execute(self, statement):
        self.executed.append(statement)
        return SimpleNamespace(scalar_one_or_none=lambda: self.document)

    async def scalar(self, statement):
        self.executed.append(statement)
        return self.document

    async def scalars(self, statement):
        self.executed.append(statement)
        return self.versions

    async def flush(self):
        pass


class Store:
    def __init__(self, error=None):
        self.error = error
        self.deleted = []

    def delete_document(self, **kwargs):
        if self.error:
            raise self.error
        self.deleted.append(kwargs)


class S3:
    def __init__(self):
        self.deleted = []

    def key_from_reference(self, reference):
        return reference.removeprefix("s3://private-bucket/")

    def delete(self, key):
        self.deleted.append(key)


def make_factory(document, versions):
    session = Session(document, versions)

    @asynccontextmanager
    async def begin():
        yield session

    return SimpleNamespace(begin=begin), session


def make_archived_document():
    document = Document(id=uuid4(), tenant_id=uuid4(), title="notes",
                        archived_at=datetime(2020, 1, 1, tzinfo=UTC))
    version = DocumentVersion(id=uuid4(), tenant_id=document.tenant_id, document_id=document.id,
                              version_number=1, status=DocumentVersionStatus.READY,
                              source_object_key="a" * 32 + ".pdf")
    return document, version


def test_cleanup_removes_search_data_and_local_files_then_marks_done(tmp_path):
    document, version = make_archived_document()
    source = tmp_path / version.source_object_key
    source.write_bytes(b"private document")
    factory, _ = make_factory(document, [version])
    store = Store()

    assert asyncio.run(cleanup_one(factory, store, tmp_path)) is True
    assert store.deleted == [{"tenant_id": str(document.tenant_id), "document_id": str(document.id)}]
    assert not source.exists()
    assert document.cleanup_completed_at is not None


def test_cleanup_retries_after_search_delete_failure_without_deleting_source(tmp_path):
    document, version = make_archived_document()
    source = tmp_path / version.source_object_key
    source.write_bytes(b"private document")
    factory, _ = make_factory(document, [version])
    store = Store(RuntimeError("search store unavailable"))

    with pytest.raises(RuntimeError, match="search store unavailable"):
        asyncio.run(cleanup_one(factory, store, tmp_path))
    assert source.exists()
    assert document.cleanup_completed_at is None


def test_cleanup_removes_s3_objects_after_search_data(tmp_path):
    document, version = make_archived_document()
    version.source_object_key = "s3://private-bucket/" + version.source_object_key
    factory, _ = make_factory(document, [version])
    store, storage = Store(), S3()

    assert asyncio.run(cleanup_one(factory, store, tmp_path, storage)) is True
    assert storage.deleted == ["a" * 32 + ".pdf"]
    assert document.cleanup_completed_at is not None


def test_cleanup_query_waits_for_archive_age_and_running_jobs(tmp_path):
    document, _ = make_archived_document()
    factory, session = make_factory(document, [])

    assert asyncio.run(cleanup_one(factory, Store(), tmp_path)) is True
    sql = str(session.executed[0].compile(compile_kwargs={"literal_binds": True}))
    assert "archived_at" in sql and "cleanup_completed_at" in sql
    assert "ingestion_jobs" in sql and "RUNNING" in sql


def test_cleanup_rejects_unexpected_local_key(tmp_path):
    document, version = make_archived_document()
    version.source_object_key = "../keep.txt"
    factory, _ = make_factory(document, [version])

    with pytest.raises(ValueError, match="Invalid local document storage key"):
        asyncio.run(cleanup_one(factory, Store(), tmp_path))
    assert document.cleanup_completed_at is None


def test_cleanup_stops_when_no_archived_document_is_ready(tmp_path):
    factory, _ = make_factory(None, [])
    assert asyncio.run(cleanup_one(factory, Store(), tmp_path)) is False

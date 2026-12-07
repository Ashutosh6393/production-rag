import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.storage.audit_s3 import find_candidates
from app.storage.s3 import S3Storage

NOW = datetime(2026, 1, 2, tzinfo=UTC)
OLD = NOW - timedelta(days=2)
NEW = NOW - timedelta(hours=1)


class Session:
    def __init__(self, referenced=(), fail=False):
        self.referenced = set(referenced)
        self.fail = fail
        self.queries = 0

    async def scalars(self, statement):
        self.queries += 1
        if self.fail:
            raise RuntimeError("database unavailable")
        names = next(iter(statement.compile().params.values()))
        return [name for name in names if name in self.referenced]


def storage_with_pages(pages):
    client = Mock()
    client.get_paginator.return_value.paginate.return_value = pages
    return S3Storage(client, "private-documents"), client


def test_s3_candidates_filter_pages_and_references():
    old = "a" * 32 + ".pdf"
    referenced = "b" * 32 + ".pdf"
    recent = "c" * 32 + ".pdf"
    storage, client = storage_with_pages([
        {"Contents": [{"Key": old, "LastModified": OLD}, {"Key": "notes.pdf", "LastModified": OLD}]},
        {"Contents": [{"Key": referenced, "LastModified": OLD}, {"Key": recent, "LastModified": NEW}]},
    ])
    session = Session([storage.reference(referenced), "s3://other-bucket/" + old])
    assert asyncio.run(find_candidates(storage, session, cutoff=NOW - timedelta(days=1))) == [old]
    client.get_paginator.return_value.paginate.assert_called_once_with(Bucket="private-documents")
    client.delete_object.assert_not_called()


def test_s3_candidates_check_all_database_batches():
    names = [f"{number:032x}.pdf" for number in range(501)]
    storage, _ = storage_with_pages([{"Contents": [{"Key": key, "LastModified": OLD} for key in names]}])
    session = Session([storage.reference(names[-1])])
    result = asyncio.run(find_candidates(storage, session, cutoff=NOW))
    assert len(result) == 500
    assert names[-1] not in result
    assert session.queries == 2


def test_s3_empty_bucket_checks_database():
    storage, _ = storage_with_pages([{}])
    session = Session()
    assert asyncio.run(find_candidates(storage, session, cutoff=NOW)) == []
    assert session.queries == 1


def test_s3_failure_does_not_return_candidates():
    storage, client = storage_with_pages([])
    client.get_paginator.return_value.paginate.side_effect = RuntimeError("storage unavailable")
    with pytest.raises(RuntimeError, match="storage unavailable"):
        asyncio.run(find_candidates(storage, Session(), cutoff=NOW))
    client.delete_object.assert_not_called()


def test_s3_database_failure_does_not_return_candidates():
    storage, client = storage_with_pages([{"Contents": [{"Key": "a" * 32 + ".pdf", "LastModified": OLD}]}])
    with pytest.raises(RuntimeError, match="database unavailable"):
        asyncio.run(find_candidates(storage, Session(fail=True), cutoff=NOW))
    client.delete_object.assert_not_called()


def test_s3_candidates_include_generated_text_files():
    key = "a" * 32 + ".txt"
    storage, _ = storage_with_pages([{"Contents": [{"Key": key, "LastModified": OLD}]}])
    assert asyncio.run(find_candidates(storage, Session(), cutoff=NOW)) == [key]


def test_s3_candidates_include_generated_html_files():
    key = "a" * 32 + ".html"
    storage, _ = storage_with_pages([{"Contents": [{"Key": key, "LastModified": OLD}]}])
    assert asyncio.run(find_candidates(storage, Session(), cutoff=NOW)) == [key]


def test_s3_candidates_include_generated_docx_files():
    key = "a" * 32 + ".docx"
    storage, _ = storage_with_pages([{"Contents": [{"Key": key, "LastModified": OLD}]}])
    assert asyncio.run(find_candidates(storage, Session(), cutoff=NOW)) == [key]

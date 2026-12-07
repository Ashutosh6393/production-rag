import asyncio
import os

import pytest

from app.storage.audit_local import find_candidates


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


def make_file(directory, name, modified):
    path = directory / name
    path.write_bytes(b"PDF")
    os.utime(path, (modified, modified))
    return path


def test_candidates_exclude_referenced_recent_and_unrelated_files(tmp_path):
    old_unreferenced = make_file(tmp_path, "a" * 32 + ".pdf", 100)
    referenced = make_file(tmp_path, "b" * 32 + ".pdf", 100)
    recent = make_file(tmp_path, "c" * 32 + ".pdf", 300)
    unrelated = make_file(tmp_path, "notes.pdf", 100)
    (tmp_path / ("d" * 32 + ".pdf")).mkdir()
    session = Session([referenced.name])

    result = asyncio.run(find_candidates(tmp_path, session, cutoff=200))

    assert result == [old_unreferenced.name]
    assert all(path.exists() for path in (old_unreferenced, referenced, recent, unrelated))


def test_candidates_check_all_batches(tmp_path):
    names = [f"{number:032x}.pdf" for number in range(501)]
    for name in names:
        make_file(tmp_path, name, 100)
    session = Session([names[-1]])
    result = asyncio.run(find_candidates(tmp_path, session, cutoff=200))
    assert len(result) == 500
    assert names[-1] not in result
    assert session.queries == 2


def test_database_error_does_not_return_candidates(tmp_path):
    path = make_file(tmp_path, "a" * 32 + ".pdf", 100)
    with pytest.raises(RuntimeError, match="database unavailable"):
        asyncio.run(find_candidates(tmp_path, Session(fail=True), cutoff=200))
    assert path.exists()


def test_missing_directory_fails(tmp_path):
    with pytest.raises(FileNotFoundError):
        asyncio.run(find_candidates(tmp_path / "missing", Session(), cutoff=200))


def test_candidates_include_generated_text_files(tmp_path):
    path = make_file(tmp_path, "a" * 32 + ".txt", 100)
    assert asyncio.run(find_candidates(tmp_path, Session(), cutoff=200)) == [path.name]


def test_candidates_include_generated_html_files(tmp_path):
    path = make_file(tmp_path, "a" * 32 + ".html", 100)
    assert asyncio.run(find_candidates(tmp_path, Session(), cutoff=200)) == [path.name]


def test_candidates_include_generated_docx_files(tmp_path):
    path = make_file(tmp_path, "a" * 32 + ".docx", 100)
    assert asyncio.run(find_candidates(tmp_path, Session(), cutoff=200)) == [path.name]

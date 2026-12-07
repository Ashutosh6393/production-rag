from pathlib import Path
from unittest.mock import Mock

import pymupdf
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.ingestion.chunking.splitter import split_document
from app.ingestion.exceptions import ExtractionError
from app.ingestion.parsers.pdf import PDFParser


def make_pdf(path: Path, *, pages=2, first_has_text=True):
    with pymupdf.open() as document:
        for index in range(pages):
            page = document.new_page()
            if index == 0 and first_has_text:
                page.insert_text((72, 72), "Already searchable.")
        document.save(path)


def test_default_does_not_run_ocr(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    make_pdf(path, pages=1, first_has_text=False)
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", Mock(side_effect=AssertionError("unexpected OCR")))
    result = PDFParser().parse(path)
    assert result.pages[0].text == "" and not result.pages[0].ocr_used


def test_ocr_only_reads_empty_pages_and_keeps_page_provenance(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    make_pdf(path)
    original = pymupdf.Page.get_text
    marker = object()
    ocr = Mock(return_value=marker)
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", ocr)

    def get_text(page, *args, **kwargs):
        if kwargs.get("textpage") is marker:
            return "Recognized scan."
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_text", get_text)
    result = PDFParser(ocr_enabled=True, ocr_language="eng", ocr_tessdata_dir=tmp_path).parse(path)
    assert result.pages[0].text.startswith("Already searchable") and not result.pages[0].ocr_used
    assert result.pages[1].text == "Recognized scan." and result.pages[1].ocr_used
    ocr.assert_called_once_with(language="eng", dpi=150, full=True, tessdata=str(tmp_path))
    chunks = split_document(result)
    assert chunks[0].page_numbers == (1,) and "ocr_used" not in chunks[0].metadata
    assert chunks[1].page_numbers == (2,) and chunks[1].metadata["ocr_used"] is True


def test_ocr_failure_is_safe(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    make_pdf(path, pages=1, first_has_text=False)
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", Mock(side_effect=RuntimeError("private image data")))
    with pytest.raises(ExtractionError) as error:
        PDFParser(ocr_enabled=True).parse(path)
    assert "private image data" not in str(error.value)


def test_ocr_page_count_is_bounded(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    make_pdf(path, pages=2, first_has_text=False)
    monkeypatch.setattr("app.ingestion.parsers.pdf._MAX_OCR_PAGES", 1, raising=False)
    original = pymupdf.Page.get_text
    marker = object()
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", Mock(return_value=marker))
    monkeypatch.setattr(pymupdf.Page, "get_text", lambda page, *a, **kw: "Found" if kw.get("textpage") is marker else original(page, *a, **kw))
    with pytest.raises(ExtractionError, match="page limit"):
        PDFParser(ocr_enabled=True).parse(path)


def test_ocr_page_size_is_bounded(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    make_pdf(path, pages=1, first_has_text=False)
    monkeypatch.setattr("app.ingestion.parsers.pdf._MAX_OCR_PIXELS", 1, raising=False)
    ocr = Mock()
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", ocr)
    with pytest.raises(ExtractionError, match="size limit"):
        PDFParser(ocr_enabled=True).parse(path)
    ocr.assert_not_called()


@pytest.mark.parametrize("language", ["", "../eng", "eng+", "eng;bad"])
def test_invalid_ocr_language_is_rejected(language):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ocr_language=language)


def test_factory_passes_ocr_settings(monkeypatch, tmp_path):
    from app.ingestion.embeddings.base import EmbeddingProvider
    from app.ingestion.factory import create_ingestion_service

    parser = Mock()
    monkeypatch.setattr("app.ingestion.factory.PDFParser", parser)
    create_ingestion_service(embedding_provider=Mock(spec=EmbeddingProvider), ocr_enabled=True,
                             ocr_language="eng", ocr_tessdata_dir=tmp_path)
    parser.assert_called_once_with(ocr_enabled=True, ocr_language="eng", ocr_tessdata_dir=tmp_path)


def test_api_passes_ocr_settings_to_ingestion_factory(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    from fastapi.testclient import TestClient

    import app.api.app as api_app

    settings = Settings(_env_file=None, database_url="postgresql+asyncpg://user:pass@localhost/test",
                        local_api_key="local-key", ocr_enabled=True, ocr_language="eng", ocr_tessdata_dir=tmp_path)
    database = Mock(dispose=AsyncMock())
    processor = Mock()
    factory = Mock()
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)
    monkeypatch.setattr(api_app, "Database", Mock(return_value=database))
    monkeypatch.setattr(api_app, "QdrantClientManager", Mock())
    monkeypatch.setattr(api_app, "DocumentProcessingService", processor)
    monkeypatch.setattr(api_app, "create_ingestion_service", factory)
    with TestClient(api_app.app):
        processor.call_args.kwargs["ingestion_factory"]()
    assert factory.call_args.kwargs["ocr_enabled"] is True
    assert factory.call_args.kwargs["ocr_language"] == "eng"
    assert factory.call_args.kwargs["ocr_tessdata_dir"] == tmp_path


def test_worker_passes_ocr_settings_to_ingestion_factory(monkeypatch, tmp_path):
    import asyncio
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.workers import tasks

    settings = Settings(_env_file=None, ocr_enabled=True, ocr_language="eng", ocr_tessdata_dir=tmp_path)
    processor = Mock()
    factory = Mock()
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(tasks, "Database", Mock(return_value=Mock(dispose=AsyncMock())))
    monkeypatch.setattr(tasks, "QdrantClientManager", Mock())
    monkeypatch.setattr(tasks, "DocumentProcessingService", processor)
    monkeypatch.setattr(tasks, "create_ingestion_service", factory)
    monkeypatch.setattr(tasks, "process_job", AsyncMock(return_value=True))
    asyncio.run(tasks.run_worker_job(uuid4(), uuid4()))
    processor.call_args.kwargs["ingestion_factory"]()
    assert factory.call_args.kwargs["ocr_enabled"] is True
    assert factory.call_args.kwargs["ocr_language"] == "eng"
    assert factory.call_args.kwargs["ocr_tessdata_dir"] == tmp_path

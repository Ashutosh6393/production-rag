import pytest
from pydantic import ValidationError

from app.ingestion.chunking.schemas import DocumentChunk
from app.ingestion.chunking.splitter import split_document
from app.ingestion.exceptions import DocumentNotFoundError, InvalidDocumentError, UnsupportedDocumentError
from app.ingestion.parsers.text import TextParser


def test_text_has_no_invented_page_numbers(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_bytes(b"\xef\xbb\xbfHello world.\nSecond line.")
    result = TextParser().parse(path)
    assert result.source_format == "txt"
    assert result.source_name == "notes.txt"
    assert result.page_count == 0
    assert result.full_text == "Hello world.\nSecond line."
    assert result.pages[0].page_number is None
    chunks = split_document(result)
    assert chunks[0].source_name == "notes.txt"
    assert chunks[0].page_numbers == ()
    assert chunks[0].metadata["source_format"] == "txt"


@pytest.mark.parametrize("data", [b"hello\xff", b"hello\x00world"])
def test_invalid_text_is_rejected(tmp_path, data):
    path = tmp_path / "notes.txt"
    path.write_bytes(data)
    with pytest.raises(InvalidDocumentError):
        TextParser().parse(path)


def test_text_parser_checks_file_and_extension(tmp_path):
    with pytest.raises(DocumentNotFoundError):
        TextParser().parse(tmp_path / "missing.txt")
    with pytest.raises(InvalidDocumentError):
        TextParser().parse(tmp_path)
    wrong = tmp_path / "notes.pdf"
    wrong.write_text("hello", encoding="utf-8")
    with pytest.raises(UnsupportedDocumentError):
        TextParser().parse(wrong)


def test_empty_text_has_no_chunks(tmp_path):
    path = tmp_path / "empty.txt"
    path.write_bytes(b"")
    assert split_document(TextParser().parse(path)) == []


def test_pdf_chunks_still_require_pages():
    with pytest.raises(ValidationError):
        DocumentChunk(chunk_id="one", chunk_index=0, text="text", source_name="file.pdf", page_numbers=(),
                      metadata={"source_format": "pdf"})


def test_factory_registers_text_parser():
    from unittest.mock import Mock

    from app.ingestion.embeddings.base import EmbeddingProvider
    from app.ingestion.factory import create_ingestion_service
    from app.ingestion.formats import DocumentFormat

    service = create_ingestion_service(embedding_provider=Mock(spec=EmbeddingProvider))
    assert isinstance(service.registry.get(DocumentFormat.TXT), TextParser)


def test_text_ingestion_keeps_source_without_fake_pages(tmp_path):
    from unittest.mock import Mock

    from app.ingestion.embeddings.base import EmbeddingProvider
    from app.ingestion.embeddings.schemas import EmbeddingBatchResult
    from app.ingestion.factory import create_ingestion_service

    path = tmp_path / "notes.txt"
    path.write_text("Leave is approved by a manager.", encoding="utf-8")
    provider = Mock(spec=EmbeddingProvider)
    provider.embed.return_value = EmbeddingBatchResult(model_name="test", vectors=((0.1, 0.2),))
    result = create_ingestion_service(embedding_provider=provider).process(path)
    chunk = result.embedded_document.chunks[0].chunk
    assert chunk.text == "Leave is approved by a manager."
    assert chunk.source_name == "notes.txt"
    assert chunk.page_numbers == ()

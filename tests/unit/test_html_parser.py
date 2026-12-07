import pytest
from pydantic import ValidationError

from app.ingestion.chunking.schemas import DocumentChunk
from app.ingestion.chunking.splitter import split_document
from app.ingestion.exceptions import DocumentNotFoundError, InvalidDocumentError, UnsupportedDocumentError
from app.ingestion.parsers.html import HTMLDocumentParser


@pytest.mark.parametrize("suffix", [".html", ".htm"])
def test_extracts_visible_html_without_fake_pages(tmp_path, suffix):
    path = tmp_path / f"notes{suffix}"
    path.write_text("<html><head><title>Private title</title></head><body><h1>Hello &amp; welcome</h1>"
                    "<p>First <b>important</b> paragraph.</p><script>steal()</script>"
                    "<style>.secret {color:red}</style><template>hidden</template><p>Second paragraph.</p>"
                    "</body></html>", encoding="utf-8")
    result = HTMLDocumentParser().parse(path)
    assert result.source_format == "html"
    assert result.page_count == 0
    assert result.pages[0].page_number is None
    assert "Hello & welcome" in result.full_text
    assert "First important paragraph." in result.full_text
    assert "Second paragraph." in result.full_text
    for hidden in ("Private title", "steal()", ".secret", "hidden"):
        assert hidden not in result.full_text
    chunks = split_document(result)
    assert chunks and all(chunk.page_numbers == () for chunk in chunks)
    assert all(chunk.source_name == path.name for chunk in chunks)


@pytest.mark.parametrize("body", [b"not html", b"<p>bad\xff</p>", b"<p>bad\x00</p>", b"<p>incomplete\xc3"])
def test_invalid_html_is_rejected(tmp_path, body):
    path = tmp_path / "bad.html"
    path.write_bytes(body)
    with pytest.raises(InvalidDocumentError):
        HTMLDocumentParser().parse(path)


def test_html_parser_checks_file_and_extension(tmp_path):
    with pytest.raises(DocumentNotFoundError):
        HTMLDocumentParser().parse(tmp_path / "missing.html")
    with pytest.raises(InvalidDocumentError):
        HTMLDocumentParser().parse(tmp_path)
    path = tmp_path / "notes.txt"
    path.write_text("<p>Hello</p>", encoding="utf-8")
    with pytest.raises(UnsupportedDocumentError):
        HTMLDocumentParser().parse(path)


def test_unpaged_html_does_not_weaken_pdf_validation():
    with pytest.raises(ValidationError):
        DocumentChunk(chunk_id="one", chunk_index=0, text="text", source_name="file.pdf", page_numbers=(),
                      metadata={"source_format": "pdf"})


def test_factory_registers_html_parser():
    from unittest.mock import Mock

    from app.ingestion.embeddings.base import EmbeddingProvider
    from app.ingestion.factory import create_ingestion_service
    from app.ingestion.formats import DocumentFormat

    service = create_ingestion_service(embedding_provider=Mock(spec=EmbeddingProvider))
    assert isinstance(service.registry.get(DocumentFormat.HTML), HTMLDocumentParser)


def test_html_detection_accepts_multibyte_character_at_preview_boundary(tmp_path):
    from app.ingestion.detector import DocumentFormatDetector
    from app.ingestion.formats import DocumentFormat

    path = tmp_path / "large.html"
    path.write_bytes(b"<p>" + b"a" * (1024 * 1024 - 4) + "€".encode() + b"</p>")
    assert DocumentFormatDetector().detect(path) is DocumentFormat.HTML


def test_html_detection_rejects_incomplete_utf8_at_end_of_file(tmp_path):
    from app.ingestion.detector import DocumentFormatDetector

    path = tmp_path / "bad.html"
    path.write_bytes(b"<p>incomplete\xc3")
    with pytest.raises(InvalidDocumentError):
        DocumentFormatDetector().detect(path)

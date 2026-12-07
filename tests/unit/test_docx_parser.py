import struct
import zipfile
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.ingestion.chunking.schemas import DocumentChunk
from app.ingestion.chunking.splitter import split_document
from app.ingestion.exceptions import DocumentNotFoundError, InvalidDocumentError, UnsupportedDocumentError
from app.ingestion.parsers.docx import DOCXParser

NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def make_docx(path, body, *, duplicate=False):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", body)
        if duplicate:
            archive.writestr("word/document.xml", body)


def test_extracts_paragraphs_tables_and_no_fake_pages(tmp_path):
    path = tmp_path / "notes.docx"
    xml = f'''<w:document xmlns:w="{NS}"><w:body>
    <w:p><w:r><w:t>Hello</w:t><w:tab/><w:t>world</w:t><w:br/><w:t>next line</w:t></w:r>
    <w:del><w:r><w:t>deleted</w:t></w:r></w:del></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Table cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    </w:body></w:document>'''
    make_docx(path, xml)
    result = DOCXParser().parse(path)
    assert result.source_format == "docx" and result.page_count == 0
    assert result.pages[0].page_number is None
    assert "Hello\tworld\nnext line" in result.full_text
    assert "Table cell" in result.full_text and "deleted" not in result.full_text
    chunks = split_document(result)
    assert chunks and all(chunk.page_numbers == () for chunk in chunks)
    assert all(chunk.source_name == "notes.docx" for chunk in chunks)


def test_docx_parser_checks_file_and_format(tmp_path):
    with pytest.raises(DocumentNotFoundError):
        DOCXParser().parse(tmp_path / "missing.docx")
    with pytest.raises(InvalidDocumentError):
        DOCXParser().parse(tmp_path)
    wrong = tmp_path / "notes.txt"
    wrong.write_bytes(b"hello")
    with pytest.raises(UnsupportedDocumentError):
        DOCXParser().parse(wrong)
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"not a zip")
    with pytest.raises(InvalidDocumentError):
        DOCXParser().parse(bad)


@pytest.mark.parametrize("xml", [b"<broken>", b'<!DOCTYPE x [<!ENTITY x "secret">]><x>&x;</x>'])
def test_malformed_or_entity_xml_is_rejected(tmp_path, xml):
    path = tmp_path / "bad.docx"
    make_docx(path, xml)
    with pytest.raises(InvalidDocumentError):
        DOCXParser().parse(path)


def test_rejects_oversized_expanded_document(tmp_path, monkeypatch):
    path = tmp_path / "large.docx"
    make_docx(path, f'<w:document xmlns:w="{NS}"><w:body/></w:document>')
    monkeypatch.setattr("app.ingestion.parsers.docx._MAX_DOCUMENT_BYTES", 16)
    with pytest.raises(InvalidDocumentError):
        DOCXParser().parse(path)


def test_rejects_document_without_body(tmp_path):
    path = tmp_path / "bad.docx"
    make_docx(path, f'<w:document xmlns:w="{NS}"/>')
    with pytest.raises(InvalidDocumentError):
        DOCXParser().parse(path)


def test_ignores_word_text_outside_body(tmp_path):
    path = tmp_path / "notes.docx"
    make_docx(path, f'<w:document xmlns:w="{NS}"><w:t>outside</w:t><w:body><w:p><w:r>'
                    '<w:t>inside</w:t></w:r></w:p></w:body></w:document>')
    result = DOCXParser().parse(path)
    assert "inside" in result.full_text
    assert "outside" not in result.full_text


def test_rejects_duplicate_document_xml(tmp_path):
    path = tmp_path / "duplicate.docx"
    with pytest.warns(UserWarning, match="Duplicate name"):
        make_docx(path, f'<w:document xmlns:w="{NS}"/>', duplicate=True)
    with pytest.raises(InvalidDocumentError):
        DOCXParser().parse(path)


def test_rejects_encrypted_document_xml(tmp_path):
    path = tmp_path / "encrypted.docx"
    make_docx(path, f'<w:document xmlns:w="{NS}"/>')
    content = bytearray(path.read_bytes())
    central = content.find(b"PK\x01\x02")
    while central >= 0:
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", content, central + 28)
        name = content[central + 46:central + 46 + name_len]
        if name == b"word/document.xml":
            local = struct.unpack_from("<I", content, central + 42)[0]
            struct.pack_into("<H", content, local + 6, struct.unpack_from("<H", content, local + 6)[0] | 1)
            struct.pack_into("<H", content, central + 8, struct.unpack_from("<H", content, central + 8)[0] | 1)
            break
        central = content.find(b"PK\x01\x02", central + 46 + name_len + extra_len + comment_len)
    assert central >= 0
    path.write_bytes(content)
    with pytest.raises(InvalidDocumentError):
        DOCXParser().parse(path)


def test_pdf_chunks_still_require_real_pages():
    with pytest.raises(ValidationError):
        DocumentChunk(chunk_id="one", chunk_index=0, text="text", source_name="file.pdf", page_numbers=(),
                      metadata={"source_format": "pdf"})


def test_factory_registers_docx_parser():
    from app.ingestion.embeddings.base import EmbeddingProvider
    from app.ingestion.factory import create_ingestion_service
    from app.ingestion.formats import DocumentFormat

    service = create_ingestion_service(embedding_provider=Mock(spec=EmbeddingProvider))
    assert isinstance(service.registry.get(DocumentFormat.DOCX), DOCXParser)

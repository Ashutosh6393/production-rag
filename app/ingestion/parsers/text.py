from pathlib import Path

from app.ingestion.exceptions import DocumentNotFoundError, InvalidDocumentError, UnsupportedDocumentError
from app.ingestion.parsers.base import DocumentParser
from app.ingestion.schemas import ExtractedPage, ExtractionResult


class TextParser(DocumentParser):
    """Read UTF-8 text without assigning page numbers."""

    def parse(self, source: Path) -> ExtractionResult:
        if not source.exists():
            raise DocumentNotFoundError(f"Text file does not exist: {source.name}")
        if not source.is_file():
            raise InvalidDocumentError(f"Text source is not a file: {source.name}")
        if source.suffix.lower() != ".txt":
            raise UnsupportedDocumentError(f"Unsupported file extension: {source.suffix}")
        try:
            text = source.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise InvalidDocumentError("Text file is not valid UTF-8.") from None
        if "\x00" in text:
            raise InvalidDocumentError("Text file contains null bytes.")
        return ExtractionResult(source_name=source.name, source_format="txt", page_count=0,
                                pages=(ExtractedPage(page_number=None, text=text),))

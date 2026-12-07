import math
from pathlib import Path
from typing import Any

import pymupdf

from app.ingestion.exceptions import (
    DocumentNotFoundError,
    EncryptedDocumentError,
    ExtractionError,
    InvalidDocumentError,
    UnsupportedDocumentError,
)
from app.ingestion.parsers.base import DocumentParser
from app.ingestion.schemas import ExtractedPage, ExtractionResult

_MAX_OCR_PAGES = 20
_MAX_OCR_PIXELS = 20_000_000
_OCR_DPI = 150


class PDFParser(DocumentParser):
    """Extract text and metadata from PDF files."""

    def __init__(self, *, ocr_enabled: bool = False, ocr_language: str = "eng",
                 ocr_tessdata_dir: Path | None = None) -> None:
        self.ocr_enabled = ocr_enabled
        self.ocr_language = ocr_language
        self.ocr_tessdata_dir = ocr_tessdata_dir

    def parse(self, source: Path) -> ExtractionResult:

        if not source.exists():
            raise DocumentNotFoundError(f"PDF file does not exists: {source.name}")

        if not source.is_file():
            raise InvalidDocumentError(f"PDF file is not a file: {source.name}")

        if source.suffix.lower() != ".pdf":
            raise UnsupportedDocumentError(f"Unsupported file extension: {source.suffix}")

        pages: list[ExtractedPage] = []
        warnings: list[str] = []
        ocr_pages = 0

        try:
            with pymupdf.open(source) as document:
                if not document.is_pdf:
                    raise InvalidDocumentError("The supplied file is not a valid PDF.")

                if document.needs_pass:
                    raise EncryptedDocumentError("The supplied file is protected by a password.")

                metadata: dict[str, Any] = {
                    key: value for key, value in (document.metadata or {}).items() if value is not None
                }

                for page_index, page in enumerate(document):
                    extracted = page.get_text("text")
                    text = extracted.strip() if isinstance(extracted, str) else ""

                    used_ocr = False
                    if not text and self.ocr_enabled:
                        ocr_pages += 1
                        if ocr_pages > _MAX_OCR_PAGES:
                            raise ExtractionError("Scanned PDF exceeds the text recognition page limit.")
                        try:
                            pixels = math.ceil(page.rect.width * _OCR_DPI / 72) * math.ceil(page.rect.height * _OCR_DPI / 72)
                        except (OverflowError, ValueError):
                            raise ExtractionError("Scanned PDF exceeds the text recognition size limit.") from None
                        if pixels <= 0 or pixels > _MAX_OCR_PIXELS:
                            raise ExtractionError("Scanned PDF exceeds the text recognition size limit.")
                        try:
                            textpage = page.get_textpage_ocr(
                                language=self.ocr_language, dpi=_OCR_DPI, full=True,
                                tessdata=str(self.ocr_tessdata_dir) if self.ocr_tessdata_dir is not None else None,
                            )
                            extracted = page.get_text("text", textpage=textpage)
                            text = extracted.strip() if isinstance(extracted, str) else ""
                            used_ocr = True
                        except Exception:  # noqa: BLE001 - Recognition errors may contain private content.
                            raise ExtractionError(f"Text recognition failed on page {page_index + 1}.") from None

                    if not text:
                        warnings.append(f"Page {page_index + 1} contains no extractable text.")

                    pages.append(ExtractedPage(page_number=page_index + 1, text=text, ocr_used=used_ocr))

                page_count = document.page_count

        except pymupdf.EmptyFileError as exc:
            raise InvalidDocumentError("The PDF is empty.") from exc
        except pymupdf.FileDataError as exc:
            raise InvalidDocumentError("The PDF is currupt or unreadable") from exc

        if page_count == 0:
            warnings.append("The PDF contains no pages.")

        if pages and all(not page.text for page in pages):
            warnings.append("No extractable text was found. The document may require OCR.")

        return ExtractionResult(
            source_name=source.name,
            source_format="pdf",
            page_count=page_count,
            pages=pages,
            warnings=warnings,
            metadata=metadata,
        )

from html.parser import HTMLParser
from pathlib import Path

from app.ingestion.chunking.normalize import normalize_text
from app.ingestion.detector import DocumentFormatDetector
from app.ingestion.exceptions import InvalidDocumentError, UnsupportedDocumentError
from app.ingestion.formats import DocumentFormat
from app.ingestion.parsers.base import DocumentParser
from app.ingestion.schemas import ExtractedPage, ExtractionResult


class _VisibleText(HTMLParser):
    _HIDDEN = frozenset({"head", "script", "style", "template", "noscript"})
    _BLOCKS = frozenset({"p", "div", "section", "article", "main", "h1", "h2", "h3", "h4", "h5", "h6", "li", "br"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._HIDDEN:
            self.hidden += 1
        elif not self.hidden and tag in self._BLOCKS:
            self.parts.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._HIDDEN and self.hidden:
            self.hidden -= 1
        elif not self.hidden and tag in self._BLOCKS:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


class HTMLDocumentParser(DocumentParser):
    """Extract visible text without executing or fetching page content."""

    def parse(self, source: Path) -> ExtractionResult:
        if source.suffix.lower() not in {".html", ".htm"} and source.exists() and source.is_file():
            raise UnsupportedDocumentError(f"Unsupported file extension: {source.suffix}")
        if DocumentFormatDetector().detect(source) != DocumentFormat.HTML:
            raise UnsupportedDocumentError("Expected an HTML document.")
        try:
            text = source.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise InvalidDocumentError("HTML file is not valid UTF-8.") from None
        if "\x00" in text:
            raise InvalidDocumentError("HTML file contains null bytes.")
        parser = _VisibleText()
        parser.feed(text)
        parser.close()
        return ExtractionResult(source_name=source.name, source_format="html", page_count=0,
                                pages=(ExtractedPage(page_number=None, text=normalize_text("".join(parser.parts))),))

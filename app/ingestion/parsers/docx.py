import zipfile
from io import BytesIO
from pathlib import Path
from xml.parsers import expat

from app.ingestion.exceptions import DocumentNotFoundError, InvalidDocumentError, UnsupportedDocumentError
from app.ingestion.parsers.base import DocumentParser
from app.ingestion.schemas import ExtractedPage, ExtractionResult

_MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
_MAX_ARCHIVE_ENTRIES = 10000
_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DOCXParser(DocumentParser):
    """Read bounded Word document text without resolving XML entities."""

    def parse(self, source: Path) -> ExtractionResult:
        if not source.exists():
            raise DocumentNotFoundError(f"Word document does not exist: {source.name}")
        if not source.is_file():
            raise InvalidDocumentError(f"Word source is not a file: {source.name}")
        if source.suffix.lower() != ".docx":
            raise UnsupportedDocumentError(f"Unsupported file extension: {source.suffix}")
        return self._parse(source, source.name)

    def parse_bytes(self, content: bytes, source_name: str) -> ExtractionResult:
        """Validate and read a Word document before saving its bytes."""
        return self._parse(BytesIO(content), source_name)

    def _parse(self, source: Path | BytesIO, source_name: str) -> ExtractionResult:
        try:
            with zipfile.ZipFile(source) as archive:
                entries = archive.infolist()
                names = [entry.filename for entry in entries]
                if len(entries) > _MAX_ARCHIVE_ENTRIES or any(
                    names.count(name) != 1 for name in ("[Content_Types].xml", "word/document.xml")
                ):
                    raise InvalidDocumentError("Invalid Word document archive.")
                info = archive.getinfo("word/document.xml")
                if info.flag_bits & 1 or info.file_size > _MAX_DOCUMENT_BYTES:
                    raise InvalidDocumentError("Word document is encrypted or too large.")
                with archive.open(info) as file:
                    content = file.read(_MAX_DOCUMENT_BYTES + 1)
                if len(content) > _MAX_DOCUMENT_BYTES:
                    raise InvalidDocumentError("Word document text is too large.")
        except (zipfile.BadZipFile, OSError, RuntimeError, EOFError, NotImplementedError):
            raise InvalidDocumentError("Word document archive is invalid.") from None

        parts: list[str] = []
        deleted = 0
        in_text = 0
        root = None
        in_body = False
        saw_body = False

        def start(name: str, _attrs: dict[str, str]) -> None:
            nonlocal deleted, in_text, root, in_body, saw_body
            if root is None:
                root = name
            if name == _WORD_NS + "body":
                in_body = True
                saw_body = True
            if not in_body:
                return
            if name == _WORD_NS + "del":
                deleted += 1
            elif not deleted and name == _WORD_NS + "t":
                in_text += 1
            elif not deleted and name == _WORD_NS + "tab":
                parts.append("\t")
            elif not deleted and name in {_WORD_NS + "br", _WORD_NS + "cr"}:
                parts.append("\n")

        def end(name: str) -> None:
            nonlocal deleted, in_text, in_body
            if not in_body:
                return
            if name == _WORD_NS + "body":
                in_body = False
                return
            if name == _WORD_NS + "del":
                deleted -= 1
            elif not deleted and name == _WORD_NS + "t":
                in_text -= 1
            elif not deleted and name == _WORD_NS + "p":
                parts.append("\n\n")

        def text(data: str) -> None:
            if in_body and in_text and not deleted:
                parts.append(data)

        def reject_declaration(*_args: object) -> None:
            raise InvalidDocumentError("Word document XML declarations are not allowed.")

        parser = expat.ParserCreate(namespace_separator="}")
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = text
        parser.StartDoctypeDeclHandler = reject_declaration
        parser.EntityDeclHandler = reject_declaration
        parser.ExternalEntityRefHandler = reject_declaration
        try:
            parser.Parse(content, True)
        except expat.ExpatError:
            raise InvalidDocumentError("Word document XML is invalid.") from None
        if root != _WORD_NS + "document" or not saw_body:
            raise InvalidDocumentError("Word document XML has an invalid structure.")
        return ExtractionResult(source_name=source_name, source_format="docx", page_count=0,
                                pages=(ExtractedPage(page_number=None, text="".join(parts).strip()),))

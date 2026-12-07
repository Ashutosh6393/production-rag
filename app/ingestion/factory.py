from app.ingestion.detector import DocumentFormatDetector
from app.ingestion.embeddings.base import EmbeddingProvider
from app.ingestion.embeddings.batching import TokenBatcher
from app.ingestion.embeddings.provider import OpenAIEmbeddingProvider
from app.ingestion.embeddings.service import EmbeddingService
from app.ingestion.formats import DocumentFormat
from app.ingestion.parsers.docx import DOCXParser
from app.ingestion.parsers.html import HTMLDocumentParser
from app.ingestion.parsers.pdf import PDFParser
from app.ingestion.parsers.text import TextParser
from app.ingestion.registry import ParserRegistry
from app.ingestion.service import IngestionService


def create_ingestion_service(
    *,
    embedding_provider: EmbeddingProvider | None = None,
    api_key: str | None = None,
) -> IngestionService:
    """Build the ingestion service with its required dependencies."""

    registry = ParserRegistry()
    registry.register(DocumentFormat.PDF, PDFParser())
    registry.register(DocumentFormat.TXT, TextParser())
    registry.register(DocumentFormat.HTML, HTMLDocumentParser())
    registry.register(DocumentFormat.DOCX, DOCXParser())

    provider = embedding_provider if embedding_provider is not None else OpenAIEmbeddingProvider(api_key=api_key)

    embedding_service = EmbeddingService(
        provider=provider,
        batcher=TokenBatcher(),
    )

    return IngestionService(
        detector=DocumentFormatDetector(),
        registry=registry,
        embedding_service=embedding_service,
    )

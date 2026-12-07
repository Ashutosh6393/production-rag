import asyncio
import os
from pathlib import Path
from unittest.mock import Mock

import pymupdf
import pytest

from app.ingestion.chunking.splitter import split_document
from app.ingestion.embeddings.base import EmbeddingProvider
from app.ingestion.embeddings.schemas import EmbeddingBatchResult
from app.ingestion.factory import create_ingestion_service
from app.ingestion.parsers.pdf import PDFParser


def test_recognizes_generated_scanned_pdf(tmp_path):
    tessdata = os.environ.get("TEST_OCR_TESSDATA_DIR")
    if not tessdata:
        pytest.skip("Set TEST_OCR_TESSDATA_DIR to an English Tesseract language-data directory.")
    path = tmp_path / "scanned.pdf"
    with pymupdf.open() as text_document:
        page = text_document.new_page(width=600, height=180)
        page.insert_text((30, 95), "PROJECT CODE ORCHID 782", fontsize=28)
        image = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
        with pymupdf.open() as scanned:
            scanned_page = scanned.new_page(width=600, height=180)
            scanned_page.insert_image(scanned_page.rect, pixmap=image)
            scanned.save(path)
    result = PDFParser(ocr_enabled=True, ocr_language="eng", ocr_tessdata_dir=Path(tessdata)).parse(path)
    assert "ORCHID" in result.pages[0].text.upper()
    assert result.pages[0].page_number == 1 and result.pages[0].ocr_used
    chunks = split_document(result)
    assert chunks[0].page_numbers == (1,) and chunks[0].metadata["ocr_used"] is True
    provider = Mock(spec=EmbeddingProvider)
    provider.embed.side_effect = lambda batch: EmbeddingBatchResult(
        model_name="test", vectors=tuple((0.1, 0.2) for _ in batch)
    )
    service = create_ingestion_service(embedding_provider=provider, ocr_enabled=True,
                                       ocr_tessdata_dir=Path(tessdata))
    embedded = asyncio.run(asyncio.to_thread(service.process, path)).embedded_document.chunks[0].chunk
    assert "ORCHID" in embedded.text.upper()
    assert embedded.page_numbers == (1,) and embedded.metadata["ocr_used"] is True

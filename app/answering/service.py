from collections.abc import Sequence
from typing import Protocol

from app.answering.exceptions import AnswerProviderError
from app.answering.schemas import AnswerCitation, AnswerResult, GeneratedAnswer
from app.vector_store.schemas import VectorSearchResult


class AnswerProvider(Protocol):
    def generate(self, question: str, evidence: Sequence[VectorSearchResult]) -> GeneratedAnswer | None: ...


class AnswerService:
    """Return an answer only with citations from the retrieved evidence."""

    def __init__(self, provider: AnswerProvider) -> None:
        if provider is None:
            raise TypeError("provider cannot be None")
        self._provider = provider

    def answer(self, question: str, evidence: Sequence[VectorSearchResult]) -> AnswerResult:
        if not isinstance(question, str):
            raise TypeError("question must be a string")
        if not question.strip():
            raise ValueError("question cannot be empty")
        if not evidence:
            return AnswerResult(answer=None, citations=())

        generated = self._provider.generate(question.strip(), evidence)
        if generated is None:
            return AnswerResult(answer=None, citations=())
        if not isinstance(generated, GeneratedAnswer):
            raise AnswerProviderError("Answer provider returned an invalid result.")
        if generated.answer is None or not generated.answer.strip() or not generated.citation_chunk_ids:
            return AnswerResult(answer=None, citations=())

        by_chunk_id = {item.chunk_id: item for item in evidence}
        if any(chunk_id not in by_chunk_id for chunk_id in generated.citation_chunk_ids):
            return AnswerResult(answer=None, citations=())

        citations = tuple(
            AnswerCitation(
                document_id=by_chunk_id[chunk_id].document_id,
                chunk_id=chunk_id,
                source_name=by_chunk_id[chunk_id].source_name,
                page_numbers=by_chunk_id[chunk_id].page_numbers,
            )
            for chunk_id in dict.fromkeys(generated.citation_chunk_ids)
        )
        return AnswerResult(answer=generated.answer.strip(), citations=citations)

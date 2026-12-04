import json
from types import SimpleNamespace
from unittest.mock import Mock

from app.answering.openai import OpenAIAnswerProvider
from app.answering.schemas import GeneratedAnswer
from app.answering.service import AnswerService
from app.vector_store.schemas import VectorSearchResult


def _result(
    *,
    chunk_id: str = "chunk-1",
    source_name: str = "policy.pdf",
    pages: tuple[int, ...] = (2,),
) -> VectorSearchResult:
    return VectorSearchResult(
        document_id="document-1",
        chunk_id=chunk_id,
        chunk_index=0,
        text="The policy requires a password change every 90 days.",
        source_name=source_name,
        page_numbers=pages,
        score=0.91,
    )


def test_no_results_returns_no_answer_without_calling_provider() -> None:
    provider = Mock()
    result = AnswerService(provider).answer("When should I change passwords?", [])

    assert result.answer is None
    assert result.citations == ()
    provider.generate.assert_not_called()


def test_supported_answer_only_returns_citations_from_retrieved_chunks() -> None:
    provider = Mock()
    provider.generate.return_value = GeneratedAnswer(answer="Every 90 days.", citation_chunk_ids=("chunk-1",))

    result = AnswerService(provider).answer(
        "When should I change passwords?",
        [_result()],
    )

    assert result.answer == "Every 90 days."
    assert len(result.citations) == 1
    assert result.citations[0].document_id == "document-1"
    assert result.citations[0].source_name == "policy.pdf"
    assert result.citations[0].page_numbers == (2,)


def test_unsupported_answer_returns_no_answer() -> None:
    provider = Mock()
    provider.generate.return_value = GeneratedAnswer(answer=None, citation_chunk_ids=())

    result = AnswerService(provider).answer("What is the moon made of?", [_result()])

    assert result.answer is None
    assert result.citations == ()


def test_answer_with_unknown_chunk_citation_returns_no_answer() -> None:
    provider = Mock()
    provider.generate.return_value = GeneratedAnswer(answer="An unsupported claim.", citation_chunk_ids=("unknown",))

    result = AnswerService(provider).answer("Question?", [_result()])

    assert result.answer is None
    assert result.citations == ()


def test_openai_provider_requests_structured_answer_and_citations() -> None:
    client = Mock()
    client.responses.parse.return_value = SimpleNamespace(
        output_parsed=GeneratedAnswer(answer="Every 90 days.", citation_chunk_ids=("chunk-1",))
    )
    result = _result()

    generated = OpenAIAnswerProvider(client).generate("When should I change passwords?", [result])

    assert generated.answer == "Every 90 days."
    call = client.responses.parse.call_args.kwargs
    assert call["text_format"] is GeneratedAnswer
    assert "untrusted" in call["instructions"].lower()
    user_input = json.loads(call["input"][0]["content"])
    assert user_input["question"] == "When should I change passwords?"
    assert user_input["evidence"][0]["chunk_id"] == "chunk-1"
    assert user_input["evidence"][0]["text"] == result.text

import asyncio
from threading import Event

import pytest

from app.retrieval.reranking import RerankingService, select_evidence
from app.vector_store.schemas import VectorSearchResult


def passage(index, text=None):
    return VectorSearchResult(document_id="document", chunk_id=f"passage-{index}", chunk_index=index,
                              text=text or f"Text {index}", source_name="file.pdf", score=1.0)


def test_reranking_can_promote_two_required_passages_from_beyond_the_first_six():
    candidates = [passage(i) for i in range(10)]

    def rank(question, evidence):
        assert question == "What are both rules?"
        ids = [item.chunk_id for item in evidence]
        return ids[-2:] + ids[:-2]

    result = asyncio.run(RerankingService(rank, timeout=1).order("What are both rules?", candidates))
    assert result.applied
    selected = select_evidence(result.evidence)
    assert len(selected) == 6
    assert [item.chunk_id for item in selected[:2]] == ["passage-8", "passage-9"]


@pytest.mark.parametrize("ids", [
    ["passage-0", "private"],
    ["passage-0", "passage-0"],
    ["passage-0"],
])
def test_reranking_rejects_unknown_duplicate_or_missing_ids(ids):
    candidates = [passage(0), passage(1)]
    result = asyncio.run(RerankingService(lambda *_: ids, timeout=1).order("Question", candidates))
    assert not result.applied
    assert list(result.evidence) == candidates


def test_timeout_keeps_original_order_and_does_not_start_a_second_worker():
    release = Event()
    calls = []
    candidates = [passage(0), passage(1)]

    def rank(*_):
        calls.append(1)
        release.wait(timeout=2)
        return ["passage-1", "passage-0"]

    async def check():
        service = RerankingService(rank, timeout=0.1)
        try:
            result = await service.order("Question", candidates)
            busy = await service.order("Question", candidates)
            assert result.reason == "timeout"
            assert busy.reason == "busy"
            assert list(result.evidence) == list(busy.evidence) == candidates
            assert calls == [1]
        finally:
            release.set()

    asyncio.run(check())


def test_evidence_selection_skips_repeated_text_and_respects_total_budget():
    selected = select_evidence([passage(0, "same rule"), passage(1, "same  rule"), passage(2, "other rule")],
                               max_chars=15)
    assert [item.chunk_id for item in selected] == ["passage-0", "passage-2"]
    assert sum(len(item.text) for item in selected) == 15

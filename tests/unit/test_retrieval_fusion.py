import pytest

from app.retrieval.fusion import RankedPassage, blend_scores, reciprocal_rank_fusion


def passage(chunk, score, document="doc"):
    return RankedPassage(document, chunk, score)


def test_rrf_rewards_agreement_and_ignores_duplicates():
    fused = reciprocal_rank_fusion(
        [passage("a", 0.9), passage("a", 0.8), passage("b", 0.7)],
        [passage("c", 90), passage("b", 50), passage("b", 20)],
    )
    assert [item.chunk_id for item in fused] == ["b", "a", "c"]
    assert [item.score for item in fused] == pytest.approx([2 / 62, 1 / 61, 1 / 61])


def test_rrf_keeps_equal_chunk_ids_from_different_documents():
    fused = reciprocal_rank_fusion([passage("same", 1, "first"), passage("same", 1, "second")], [])
    assert [item.document_id for item in fused] == ["first", "second"]
    assert reciprocal_rank_fusion([], []) == []


def test_normalized_blend_ignores_scale_and_handles_tied_scores():
    fused = blend_scores(
        [passage("a", 0.82), passage("b", 0.8)],
        [passage("a", 50), passage("c", 50)],
    )
    assert [(item.chunk_id, item.score) for item in fused] == [("a", 1), ("c", 0.5), ("b", 0)]
    assert blend_scores([], []) == []
    assert blend_scores([], [passage("a", 3)])[0].score == 0.5

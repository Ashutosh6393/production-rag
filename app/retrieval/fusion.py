from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class RankedPassage:
    document_id: str
    chunk_id: str
    score: float

    @property
    def key(self) -> tuple[str, str]:
        return self.document_id, self.chunk_id


def _combine(rankings: Sequence[Sequence[RankedPassage]], *, normalized: bool) -> list[RankedPassage]:
    scores: dict[tuple[str, str], float] = {}
    best_rank: dict[tuple[str, str], int] = {}
    for ranking in rankings:
        unique: dict[tuple[str, str], RankedPassage] = {}
        for item in ranking:
            unique.setdefault(item.key, item)
        if not unique:
            continue
        low = min(item.score for item in unique.values())
        high = max(item.score for item in unique.values())
        for rank, (key, item) in enumerate(unique.items(), 1):
            if normalized:
                scaled = (item.score - low) / (high - low) if high != low else 1.0
                contribution = scaled / len(rankings)
            else:
                contribution = 1.0 / (60 + rank)
            scores[key] = scores.get(key, 0.0) + contribution
            best_rank[key] = min(best_rank.get(key, rank), rank)
    return [RankedPassage(*key, scores[key]) for key in
            sorted(scores, key=lambda key: (-scores[key], best_rank[key], key))]


def reciprocal_rank_fusion(*rankings: Sequence[RankedPassage]) -> list[RankedPassage]:
    """Fuse the rankings without comparing the original score scales."""
    return _combine(rankings, normalized=False)


def blend_scores(*rankings: Sequence[RankedPassage]) -> list[RankedPassage]:
    """Compare against equal-weight blending after per-list min-max normalization."""
    return _combine(rankings, normalized=True)

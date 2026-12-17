import asyncio
import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from app.vector_store.schemas import VectorSearchResult

logger = logging.getLogger(__name__)
MODEL_NAME = "Xenova/ms-marco-MiniLM-L-6-v2"
MAX_CANDIDATES = 20
Ranker = Callable[[str, Sequence[VectorSearchResult]], Sequence[str]]


@dataclass(frozen=True)
class RerankingResult:
    evidence: tuple[VectorSearchResult, ...]
    applied: bool
    reason: str = ""


class RerankingService:
    def __init__(self, rank: Ranker, *, timeout: float):
        self._rank = rank
        self._timeout = timeout
        self._busy = Lock()

    async def order(self, question: str, evidence: Sequence[VectorSearchResult]) -> RerankingResult:
        original = tuple(evidence[:MAX_CANDIDATES])
        if len(original) < 2:
            return RerankingResult(original, False, "too_few")
        if not self._busy.acquire(blocking=False):
            return RerankingResult(original, False, "busy")
        try:
            work = asyncio.get_running_loop().run_in_executor(None, self._run, question, original)
        except RuntimeError:
            self._busy.release()
            raise
        try:
            return await asyncio.wait_for(asyncio.shield(work), timeout=self._timeout)
        except TimeoutError:
            # The worker holds its slot until it exits. Later requests can use the original order.
            logger.warning("Local reranking timed out.")
            return RerankingResult(original, False, "timeout")

    def _run(self, question: str, evidence: tuple[VectorSearchResult, ...]) -> RerankingResult:
        try:
            by_id = {item.chunk_id: item for item in evidence}
            ordered = tuple(self._rank(question, evidence))
            if len(by_id) != len(evidence) or len(ordered) != len(evidence) or set(ordered) != by_id.keys():
                logger.warning("Local reranking returned invalid passage IDs.")
                return RerankingResult(evidence, False, "invalid_ids")
            return RerankingResult(tuple(by_id[item] for item in ordered), True)
        except Exception as error:  # noqa: BLE001 - Optional models must not break search.
            logger.warning("Local reranking failed: %s", type(error).__name__)
            return RerankingResult(evidence, False, "model_error")
        finally:
            self._busy.release()


class LocalCrossEncoder:
    """Score question and passage pairs on this machine using cached model files."""

    def __init__(self, cache_dir: Path, *, model_dir: Path | None = None):
        self._cache_dir = cache_dir
        self._model_dir = model_dir
        self._encoder = None

    def __call__(self, question: str, evidence: Sequence[VectorSearchResult]) -> Sequence[str]:
        if self._encoder is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            location = {"specific_model_path": str(self._model_dir)} if self._model_dir is not None else {}
            self._encoder = TextCrossEncoder(model_name=MODEL_NAME, cache_dir=str(self._cache_dir),
                                             threads=2, providers=["CPUExecutionProvider"], local_files_only=True,
                                             **location)
        scores = list(self._encoder.rerank(question, [item.text for item in evidence], batch_size=8))
        if len(scores) != len(evidence) or not all(math.isfinite(score) for score in scores):
            raise ValueError("Model returned invalid relevance scores.")
        order = sorted(range(len(scores)), key=lambda index: (-scores[index], index))
        return [evidence[index].chunk_id for index in order]


def select_evidence(
    evidence: Sequence[VectorSearchResult], *, limit: int = 6, max_chars: int = 12_000,
) -> list[VectorSearchResult]:
    """Keep distinct passages within the answer model's evidence budget."""
    selected: list[VectorSearchResult] = []
    seen: set[tuple[str, str]] = set()
    remaining = max_chars
    for item in evidence:
        if len(selected) >= limit or remaining <= 0:
            break
        key = (item.document_id, " ".join(item.text.split()))
        if key in seen or not item.text[:remaining].strip():
            continue
        seen.add(key)
        passage = item if len(item.text) <= remaining else item.model_copy(update={"text": item.text[:remaining]})
        selected.append(passage)
        remaining -= len(passage.text)
    return selected

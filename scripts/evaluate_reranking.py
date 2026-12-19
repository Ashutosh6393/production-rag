"""Compare live workspace answers with local reranking off and on."""
import argparse
import asyncio
import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.api import app as api
from app.config import Settings, get_settings
from app.db.models import Chunk, DocumentACL
from app.db.session import Database
from app.retrieval.reranking import LocalCrossEncoder, RerankingService
from app.vector_store.qdrant.client import QdrantClientManager
from app.vector_store.schemas import VectorSearchResult

FILES = {
    "nist-ai-100-1.pdf": "application/pdf",
    "rfc2606.txt": "text/plain",
    "rfc9116.html": "text/html",
}
HEADERS = {"X-API-Key": "disposable-rerank-check"}


class MeasuredReranker:
    def __init__(self, service: RerankingService):
        self.service = service
        self.measurements: list[dict] = []

    async def order(self, question, evidence):
        start = time.perf_counter()
        result = await self.service.order(question, evidence)
        self.measurements.append({"seconds": time.perf_counter() - start, "applied": result.applied,
                                  "reason": result.reason, "candidates": len(evidence)})
        return result


async def evaluation_chunks(settings: Settings, private_id: UUID, document_ids: list[UUID]):
    database = Database(settings)
    try:
        async with database.session_factory.begin() as session:
            await session.execute(delete(DocumentACL).where(DocumentACL.document_id == private_id))
            rows = await session.scalars(select(Chunk).where(Chunk.document_id.in_(document_ids)))
            return {(str(row.document_id), row.chunk_id): (row.text, row.source_name, row.page_numbers)
                    for row in rows}
    finally:
        await database.dispose()


def matches(pattern: str, content: str) -> bool:
    return bool(re.search(pattern, " ".join(content.split()), re.IGNORECASE))


def score_response(case, body, chunks):
    _, _, expected, sources = case
    answer, citations = body["answer"], body["citations"]
    if not expected:
        return {"answer_pass": answer is None, "sources_pass": not citations}
    actual = []
    valid = bool(citations)
    for citation in citations:
        key = (citation["document_id"], citation["chunk_id"])
        item = chunks.get(key)
        if item is None or (item[1], item[2]) != (citation["source_name"], citation["page_numbers"]):
            valid = False
            continue
        actual.append(item)
    covered = all(any(
        name == source[0] and matches(source[1], text) and (len(source) == 2 or source[2] in pages)
        for text, name, pages in actual
    ) for source in sources)
    return {"answer_pass": all(matches(pattern, answer or "") for pattern in expected),
            "sources_pass": valid and covered}


def post_with_retry(client, path, *, allowed_statuses=(), **kwargs):
    for attempt in range(3):
        started = time.perf_counter()
        response = client.post(path, **kwargs)
        elapsed = time.perf_counter() - started
        if response.status_code not in (429, 502, 503, 504):
            break
        time.sleep(2 ** attempt)
    if response.status_code not in allowed_statuses:
        response.raise_for_status()
    return response.json(), elapsed, attempt


def run(corpus: Path, output: Path, cases: list, database_url: str, cache_dir: Path, model_dir: Path | None = None):
    original_settings = api.get_settings
    base = get_settings()
    collection = "rerank_eval_" + uuid4().hex
    encoder = LocalCrossEncoder(cache_dir, model_dir=model_dir)
    warmup = [VectorSearchResult(document_id="warm", chunk_id=str(i), chunk_index=i, text=text,
                                 source_name="warm.txt", score=1) for i, text in enumerate(
                                     ["Paris is in France.", "Bread can be toasted."])]
    assert encoder("Where is Paris?", warmup)[0] == "0"
    reranker = MeasuredReranker(RerankingService(encoder, timeout=3))
    results = []
    with TemporaryDirectory() as uploads:
        settings = Settings(_env_file=None, database_url=database_url, qdrant_url=base.qdrant_url,
                            qdrant_api_key=base.qdrant_api_key, qdrant_collection_name=collection,
                            openai_api_key=base.openai_api_key, local_api_key=HEADERS["X-API-Key"],
                            local_upload_directory=Path(uploads))
        api.get_settings = lambda: settings
        manager = QdrantClientManager(settings)
        try:
            with TestClient(api.app) as client:
                def upload(name, data, mime):
                    for _ in range(3):
                        body, _, _ = post_with_retry(client, "/documents", content=data,
                                                     headers=HEADERS | {"X-Filename": name, "Content-Type": mime})
                        if body["status"] == "READY":
                            return UUID(body["document_id"])
                        time.sleep(2)
                    raise RuntimeError(f"Upload failed for {name}")

                docs = [upload(name, (corpus / name).read_bytes(), mime) for name, mime in FILES.items()]
                private = upload("private.txt", b"The fictional RERANK-PRIVATE-917 value is plum-stone-072.",
                                 "text/plain")
                chunks = asyncio.run(evaluation_chunks(settings, private, docs))
                for index, case in enumerate(cases):
                    pair = {"id": case[0], "question": case[1], "results": {}}
                    for enabled in ([False, True] if index % 2 == 0 else [True, False]):
                        api.app.state.reranker = reranker if enabled else None
                        reranker.measurements.clear()
                        data, elapsed, retries = post_with_retry(client, "/search/workspace", headers=HEADERS,
                                                                  json={"query": case[1]})
                        assert all(source["document_id"] != str(private) for source in data["citations"])
                        assert "plum-stone-072" not in (data["answer"] or "").lower()
                        pair["results"]["on" if enabled else "off"] = {
                            **data, **score_response(case, data, chunks), "seconds": elapsed, "retries": retries,
                            "rerank": list(reranker.measurements),
                            "passages": [chunks[(c["document_id"], c["chunk_id"])][0] for c in data["citations"]],
                        }
                    results.append(pair)
                    output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
                    print(f"{case[0]}: paired results saved ({index + 1}/{len(cases)})", flush=True)
        finally:
            api.get_settings = original_settings
            qdrant = manager.get_client()
            if qdrant.collection_exists(collection):
                qdrant.delete_collection(collection)
            manager.close()


if __name__ == "__main__":
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache-dir", type=Path, default=Path(".local/rerank-model"))
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    fixtures = Path("tests/fixtures/search_evaluation/reranking_cases.json")
    run(args.corpus, args.output, json.loads(fixtures.read_text(encoding="utf-8-sig"))[:args.limit],
        os.environ["TEST_DATABASE_URL"], args.cache_dir, args.model_dir)

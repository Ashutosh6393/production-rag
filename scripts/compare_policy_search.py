"""Compare four workspace search settings against one disposable policy corpus."""

import argparse
import asyncio
import json
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from app.retrieval.reranking import LocalCrossEncoder, RerankingService
from app.vector_store.schemas import VectorSearchResult
from scripts import run_policy_baseline as baseline
from scripts.policy_eval import load_fixture, score_case

FIXTURE = Path("tests/fixtures/search_evaluation/long_policy")
MODES = {
    "both_off": (False, False),
    "rewrite_only": (True, False),
    "rerank_only": (False, True),
    "both_on": (True, True),
}


def mode_check(rows, cases):
    actual = Counter((row["mode"], row["case"]["id"]) for row in rows)
    return actual == {(mode, case["id"]): 1 for mode in MODES for case in cases}


class TimedReranker:
    """Give each search a turn with the real local model and measure the wait."""

    def __init__(self, service, active):
        self.service = service
        self.active = active
        self.queue = asyncio.Lock()

    async def order(self, question, evidence):
        started = time.perf_counter()
        async with self.queue:
            acquired = time.perf_counter()
            result = await self.service.order(question, evidence)
        self.active.get().rerank = {
            "seconds": time.perf_counter() - acquired,
            "wait_seconds": acquired - started,
            "applied": result.applied,
            "reason": result.reason,
            "ordered": [(item.document_id, item.chunk_index) for item in result.evidence],
        }
        return result


def compare(client, settings, measured, cases, workspaces, chunks, facts, positions, active, output, result, workers):
    search = baseline.search
    chunk_index = {key: index for (_, index), key in positions.items()}
    fuse, build, rewrite = search.reciprocal_rank_fusion, search.build_search_services, search.rewrite_query

    def capture_rewrite(client, question):
        started = time.perf_counter()
        query = rewrite(client, question)
        trace = active.get()
        trace.search_query = query
        trace.rewrite_seconds = time.perf_counter() - started
        return query

    def capture(case):
        trace = baseline.Trace()
        trace.fuse, trace.build = fuse, build
        trace.search_query, trace.rewrite_seconds, trace.rerank = case["question"], None, None
        token = active.set(trace)
        try:
            row = baseline.capture_case(client, case, workspaces, chunks, facts, positions, trace)
        finally:
            active.reset(token)
        if row["response"]["status"] != "forbidden" and not trace.ranked:
            raise RuntimeError(f"Missing capture for {case['id']}")
        initial = list(dict.fromkeys(trace.ranked))
        after = initial
        if trace.rerank:
            head = [positions[tuple(position)] for position in trace.rerank["ordered"]]
            reranked = set(head)
            after = head + [key for key in initial if key not in reranked]
        row.update(
            search_query=trace.search_query, rewrite_seconds=trace.rewrite_seconds, rerank=trace.rerank,
            ranked_after=after, initial_retrieval=row["scores"]["retrieval"],
            required={label: sorted(facts[label]) for label in case["required"]},
        )
        row["ranked"] = [item | {"chunk_index": chunk_index[item["key"]]} for item in row["ranked"]]
        row["scores"] = score_case(case, row["response"], chunks, facts, after, row["selected"],
                                   observed=trace.observed)
        return row

    with (
        patch.object(search, "reciprocal_rank_fusion", lambda *args: active.get().fusion(*args)),
        patch.object(search, "build_search_services", lambda *args: active.get().services(*args)),
        patch.object(search, "rewrite_query", capture_rewrite),
        ThreadPoolExecutor(max_workers=workers) as pool,
    ):
        for index, (mode, (rewrite_on, rerank_on)) in enumerate(MODES.items()):
            baseline.api.app.state.settings = settings.model_copy(
                update={"workspace_query_rewrite_enabled": rewrite_on}
            )
            baseline.api.app.state.reranker = measured if rerank_on else None
            shift = index * 3 % len(cases)
            ordered = cases[shift:] + cases[:shift]
            for row in pool.map(capture, ordered):
                result["rows"].append(row | {"mode": mode})
                checkpoint = output.with_suffix(".tmp")
                checkpoint.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
                checkpoint.replace(output)
                print(mode, row["case"]["id"], row["response"]["status"], round(row["seconds"], 2), flush=True)
    if not mode_check(result["rows"], cases):
        raise RuntimeError("Comparison is missing cases.")
    if any(not row["scores"]["permission_pass"] for row in result["rows"]):
        raise RuntimeError("Permission check failed. See saved results.")


def run(url, output, workers):
    baseline.check_url(url)
    docs, cases = load_fixture(FIXTURE)
    base = baseline.get_settings()
    active = ContextVar("trace")
    encoder = LocalCrossEncoder(base.workspace_rerank_cache_dir, model_dir=base.workspace_rerank_model_dir)
    warm = [VectorSearchResult(document_id="warm", chunk_id="warm", chunk_index=0, text="A rail station.",
                               source_name="warm.txt", score=1)]
    if encoder("Where do trains stop?", warm) != ["warm"]:
        raise RuntimeError("Reranker warm-up failed.")
    measured = TimedReranker(RerankingService(encoder, timeout=base.workspace_rerank_timeout_seconds), active)
    with TemporaryDirectory() as uploads:
        settings = baseline.Settings(
            _env_file=None, database_url=url, local_upload_directory=Path(uploads),
            qdrant_url=base.qdrant_url, qdrant_api_key=base.qdrant_api_key,
            qdrant_collection_name="policy_eval_" + uuid4().hex,
            openai_api_key=base.openai_api_key, auth_mode="auth0", auth0_domain="eval.example.com",
            auth0_audience="policy-eval-api", auth0_client_id="policy-eval-client", auth0_required_scope="rag:access",
        )
        workspaces, member = asyncio.run(baseline.seed(settings))
        manager = baseline.QdrantClientManager(settings)
        try:
            with (
                patch.object(baseline.api, "get_settings", lambda: settings),
                baseline.TestClient(baseline.api.app) as client,
            ):
                baseline.api.app.state.auth0_verifier = SimpleNamespace(verify=baseline.verify_test_token)

                def upload(doc):
                    response, _, _ = baseline.post_with_retry(
                        client, "/documents", content=baseline.content(doc),
                        headers=baseline.headers("admin", workspaces[doc["workspace"]])
                        | {"X-Filename": doc["file"], "Content-Type": "text/plain"},
                    )
                    if response["status"] != "READY":
                        raise RuntimeError(f"Failed to index {doc['file']}.")
                    return UUID(response["document_id"]), doc

                with ThreadPoolExecutor(max_workers=5) as pool:
                    uploads_with_ids = list(pool.map(upload, docs))
                chunks, facts, positions = asyncio.run(baseline.grant_and_load(settings, uploads_with_ids, member))
                missing = {label for case in cases for label in case["required"] if not facts[label]}
                if missing:
                    raise RuntimeError(f"Gold passages missing after upload: {sorted(missing)}")
                result = {"modes": MODES, "passages": settings.workspace_answer_passage_limit,
                          "chunk_counts": dict(Counter(chunk["document"] for chunk in chunks.values())),
                          "workers": workers, "rows": []}
                print("Indexed", len(chunks), "passages from", len(docs), "policies.", flush=True)
                output.parent.mkdir(parents=True, exist_ok=True)
                compare(client, settings, measured, cases, workspaces, chunks, facts, positions, active,
                        output, result, workers)
        finally:
            vector = manager.get_client()
            if vector.collection_exists(settings.qdrant_collection_name):
                vector.delete_collection(settings.qdrant_collection_name)
            manager.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--output", type=Path, default=Path(".local/policy-eval/long-comparison.json"))
    args = parser.parse_args()
    run(os.environ["TEST_DATABASE_URL"], args.output, args.workers)

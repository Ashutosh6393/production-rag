"""Run the labelled policy corpus through the real workspace routes in a disposable test stack."""
import argparse
import asyncio
import json
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import app as api
from app.api.auth import InvalidAccessToken, VerifiedIdentity
from app.api.routes import search
from app.config import Settings, get_settings
from app.db.models import Chunk, DocumentACL, DocumentACLPrincipalType, DocumentPermission, Tenant, User
from app.db.models.workspace_membership import WorkspaceMembership
from app.db.session import Database
from app.vector_store.qdrant.client import QdrantClientManager
from scripts.evaluate_reranking import post_with_retry
from scripts.policy_eval import load_fixture, score_case

ISSUER = "https://eval.example.com/"


def norm(text):
    return " ".join(text.split())


def content(doc):
    return (doc["title"] + "\n\n" + "\n\n".join(doc["sections"].values()) + "\n").encode("utf8")


def check_url(url):
    parts = urlsplit(url)
    if (parts.scheme != "postgresql+asyncpg" or parts.hostname not in {"localhost", "127.0.0.1", "::1"}
            or not parts.path.startswith("/policy_eval_")):
        raise ValueError("Use a loopback PostgreSQL database named policy_eval_*.")


def verify_test_token(token):
    if token not in {"admin", "member"}:
        raise InvalidAccessToken("Invalid evaluation token.")
    return VerifiedIdentity(issuer=ISSUER, subject=token)


async def seed(settings):
    database = Database(settings)
    try:
        async with database.session_factory.begin() as session:
            if await session.scalar(select(Tenant.id).limit(1)) is not None:
                raise RuntimeError("Evaluation requires a fresh, empty migrated database.")
            workspaces = {key: Tenant(id=uuid4(), name=key, slug=f"policy-eval-{key}") for key in ("main", "field")}
            users = {key: User(id=uuid4(), issuer=ISSUER, subject=key) for key in ("admin", "member")}
            session.add_all([*workspaces.values(), *users.values()])
            await session.flush()
            session.add_all(WorkspaceMembership(tenant_id=workspaces[workspace].id, user_id=users[role].id,
                                                 role=role.upper()) for workspace, role in
                            (("main", "admin"), ("main", "member"), ("field", "admin")))
            return {k: v.id for k, v in workspaces.items()}, users["member"].id
    finally:
        await database.dispose()


async def grant_and_load(settings, uploads, member):
    database = Database(settings)
    try:
        async with database.session_factory.begin() as session:
            docs = dict(uploads)
            rows = await session.scalars(select(Chunk).where(Chunk.document_id.in_(docs)))
            chunks, facts, positions = {}, defaultdict(set), {}
            granted = set()
            for item in rows:
                doc = docs[item.document_id]
                key = f"{item.document_id}/{item.chunk_id}"
                positions[(str(item.document_id), item.chunk_index)] = key
                chunks[key] = {"document": doc["file"], "workspace": doc["workspace"], "page": item.page_numbers,
                               "restricted": doc["restricted"], "version": str(item.document_version_id)}
                if doc["workspace"] == "main" and not doc["restricted"] and item.document_id not in granted:
                    session.add(DocumentACL(tenant_id=item.tenant_id, document_id=item.document_id,
                                principal_type=DocumentACLPrincipalType.USER, principal_id=member,
                                permission=DocumentPermission.READ))
                    granted.add(item.document_id)
                for label, quote in doc["sections"].items():
                    if norm(quote) in norm(item.text):
                        facts[label].add(key)
            return chunks, facts, positions
    finally:
        await database.dispose()


class Trace:
    """Capture ranks and actual model input without adding a debug endpoint."""

    def __init__(self):
        self.clear()
        self.fuse = search.reciprocal_rank_fusion
        self.build = search.build_search_services

    def clear(self):
        self.ranked = []
        self.observed = []
        self.evidence = []

    def fusion(self, *rankings):
        result = self.fuse(*rankings)
        self.observed = [f"{item.document_id}/{item.chunk_id}" for ranking in rankings for item in ranking]
        self.ranked = [f"{item.document_id}/{item.chunk_id}" for item in result]
        return result

    def services(self, *args):
        client, retrieval, answer = self.build(*args)
        original = answer.answer

        def capture(question, evidence):
            self.evidence = list(evidence)
            return original(question, evidence)

        answer.answer = capture
        return client, retrieval, answer


def headers(role, workspace):
    return {"Authorization": f"Bearer {role}", "X-Workspace-ID": str(workspace)}


def capture_case(client, case, workspaces, chunks, facts, positions, trace):
    trace.clear()
    response, seconds, retries = post_with_retry(
        client, "/search/workspace", headers=headers(case["role"], workspaces[case["workspace"]]),
        json={"query": case["question"]}, allowed_statuses={403},
    )
    if response.get("detail") == "Workspace access denied.":
        response = {"status": "forbidden", "answer": None, "citations": []}
    citations = [item | {"key": f"{item['document_id']}/{item['chunk_id']}"} for item in response["citations"]]
    response["citations"] = citations
    selected = [positions[(item.document_id, item.chunk_index)] for item in trace.evidence]
    scores = score_case(case, response, chunks, facts, trace.ranked, selected, observed=trace.observed)
    return {
        "case": case, "response": response, "scores": scores, "seconds": seconds, "retries": retries,
        "ranked": [{"key": key, **chunks[key]} for key in dict.fromkeys(trace.ranked) if key in chunks],
        "selected": selected, "retrieved_contexts": [item.text for item in trace.evidence]
        if scores["permission_pass"] else [],
    }


def run(url, output, docs, cases, args):
    check_url(url)
    base = get_settings()
    collection = "policy_eval_" + uuid4().hex
    trace = Trace()
    if not base.openai_api_key:
        raise ValueError("Configure OPENAI_API_KEY for the evaluation.")
    with TemporaryDirectory() as uploads:
        settings = Settings(
            _env_file=None, database_url=url, local_upload_directory=Path(uploads),
            qdrant_url=base.qdrant_url, qdrant_api_key=base.qdrant_api_key, qdrant_collection_name=collection,
            openai_api_key=base.openai_api_key, auth_mode="auth0", auth0_domain="eval.example.com",
            auth0_audience="policy-eval-api", auth0_client_id="policy-eval-client", auth0_required_scope="rag:access",
            workspace_query_rewrite_enabled=args.rewrite, workspace_answer_passage_limit=args.passages,
        )
        workspaces, member = asyncio.run(seed(settings))
        manager = QdrantClientManager(settings)
        try:
            with (
                patch.object(api, "get_settings", lambda: settings),
                patch.object(search, "reciprocal_rank_fusion", trace.fusion),
                patch.object(search, "build_search_services", trace.services),
                TestClient(api.app) as client,
            ):
                api.app.state.auth0_verifier = SimpleNamespace(verify=verify_test_token)

                def upload(doc):
                    published, _, _ = post_with_retry(
                        client, "/documents", content=content(doc),
                        headers=headers("admin", workspaces[doc["workspace"]])
                        | {"X-Filename": doc["file"], "Content-Type": "text/plain"},
                    )
                    if published["status"] != "READY":
                        raise RuntimeError(f"Failed to publish {doc['file']}.")
                    return UUID(published["document_id"]), doc

                with ThreadPoolExecutor(max_workers=3) as pool:
                    chunks, facts, positions = asyncio.run(grant_and_load(settings, list(pool.map(upload, docs)), member))
                missing = {label for case in cases for label in case["required"] if not facts.get(label)}
                if missing:
                    raise RuntimeError(f"Reference excerpts were not found after ingestion: {sorted(missing)}")
                result = {"settings": {"search": "hybrid", "rewriting": args.rewrite, "reranking": False,
                                       "passages": args.passages},
                          "planned_cases": len(cases), "rows": []}
                output.parent.mkdir(parents=True, exist_ok=True)
                for case in cases:
                    row = capture_case(client, case, workspaces, chunks, facts, positions, trace)
                    result["rows"].append(row)
                    output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8")
                    print(f"{case['id']}  {row['response']['status']}  {row['seconds']:.2f}s", flush=True)
                if any(not row["scores"]["permission_pass"] for row in result["rows"]):
                    raise RuntimeError("Permission check failed. See the saved evaluation results.")
        finally:
            vector_client = manager.get_client()
            if vector_client.collection_exists(collection):
                vector_client.delete_collection(collection)
            manager.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".local/policy-eval/baseline.json"))
    parser.add_argument("--split", choices=["all", "dev", "holdout"], default="all")
    parser.add_argument("--case", action="append", help="Only run these case IDs. May be repeated.")
    parser.add_argument("--passages", type=int, default=6)
    parser.add_argument("--rewrite", action="store_true")
    parser.add_argument("--export", type=Path, help="Write readable policy files without calling any services.")
    args = parser.parse_args()
    documents, cases = load_fixture()
    if args.export:
        args.export.mkdir(parents=True, exist_ok=True)
        for document in documents:
            (args.export / document["file"]).write_bytes(content(document))
    else:
        chosen = [c for c in cases if (not args.case or c["id"] in args.case)
                  and (args.split == "all" or c["split"] == args.split)]
        if not chosen or (args.case and {c["id"] for c in chosen} != set(args.case)):
            parser.error("Unknown case ID or case excluded by split.")
        run(os.environ["TEST_DATABASE_URL"], args.output, documents, chosen, args)

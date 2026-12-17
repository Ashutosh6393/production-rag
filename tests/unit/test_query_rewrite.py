import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openai import APITimeoutError

from app.api.routes import search
from app.config import Settings
from app.retrieval.query_rewrite import RewrittenQuery, rewrite_query


def test_rewriter_sends_only_question_and_preserves_search_identifier():
    model = Mock()
    model.responses.parse.return_value.output_parsed = RewrittenQuery(query="night duty meal limit for PAVO-17")
    assert rewrite_query(model, "What is the overnight meal cap in PAVO-17?") == (
        "night duty meal limit for PAVO-17"
    )
    call = model.responses.parse.call_args.kwargs
    assert json.loads(call["input"][0]["content"]) == {"question": "What is the overnight meal cap in PAVO-17?"}
    assert call["timeout"] == 8.0


@pytest.mark.parametrize("output", [
    None,
    RewrittenQuery(query=""),
    RewrittenQuery(query="meals for PAVO-71"),
    RewrittenQuery(query="PAVO-17 " + "x" * 2000),
])
def test_unusable_rewrite_falls_back_to_original_question(output):
    model = Mock()
    model.responses.parse.return_value.output_parsed = output
    question = "What is the overnight meal cap in PAVO-17?"
    assert rewrite_query(model, question) == question


def test_model_timeout_falls_back_to_original_question():
    model = Mock()
    model.responses.parse.side_effect = APITimeoutError(request=httpx.Request("POST", "https://example.com"))
    assert rewrite_query(model, "Where is the policy?") == "Where is the policy?"


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("passage_limit", [6, 8])
def test_workspace_search_uses_rewrite_only_for_retrieval(monkeypatch, enabled, passage_limit):
    app = FastAPI()
    app.include_router(search.router)
    app.state.settings = Settings(_env_file=None, openai_api_key="test", workspace_query_rewrite_enabled=enabled,
                                  workspace_answer_passage_limit=passage_limit)
    session = Mock()
    app.state.database = SimpleNamespace(session_factory=session)
    app.state.vector_store = Mock()
    version = SimpleNamespace(tenant_id="team", id="version", search_write_id=None)
    statement = Mock()

    async def readable(*_):
        return statement

    async def versions(*_):
        return {"doc": version}

    class SessionContext:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *_):
            return None

    app.state.database.session_factory = SessionContext
    model = Mock()
    retrieval = Mock()
    retrieval.retrieve_workspace.return_value = [
        SimpleNamespace(document_id="doc", chunk_id=f"chunk-{i}", score=1) for i in range(10)
    ]
    answering = Mock()
    answering.answer.return_value = SimpleNamespace(answer=None, citations=())
    rewrite = Mock(return_value="employee food allowance")
    lexical = Mock()

    async def lexical_search(*_, query, **__):
        lexical(query)
        return []

    async def evidence(_factory, _statement, _versions, hits):
        return {("doc", hit.chunk_id): SimpleNamespace(document_id="doc", chunk_id=hit.chunk_id, chunk_index=i,
                text=f"policy {i}", source_name="file.pdf", page_numbers=[i + 1])
                for i, hit in enumerate(hits)}

    monkeypatch.setattr(search, "_readable_versions", readable)
    monkeypatch.setattr(search, "_workspace_versions", versions)
    monkeypatch.setattr(search, "_current_evidence", evidence)
    monkeypatch.setattr(search, "build_search_services", lambda *_: (model, retrieval, answering))
    monkeypatch.setattr(search, "rewrite_query", rewrite, raising=False)
    monkeypatch.setattr(search, "search_lexical", lexical_search)
    question = "What is the meal limit?"
    response = TestClient(app).post("/search/workspace", json={"query": question})
    assert response.status_code == 200, response.text
    retrieval_query = "employee food allowance" if enabled else question
    retrieval.retrieve_workspace.assert_called_once_with(
        retrieval_query, tenant_id="team", allowed_versions={"doc": "version"}, limit=30,
    )
    lexical.assert_called_once_with(retrieval_query)
    assert answering.answer.call_args.args[0] == question
    assert [item.page_numbers for item in answering.answer.call_args.args[1]] == [
        (page,) for page in range(1, passage_limit + 1)
    ]
    if enabled:
        rewrite.assert_called_once_with(model, question)
    else:
        rewrite.assert_not_called()

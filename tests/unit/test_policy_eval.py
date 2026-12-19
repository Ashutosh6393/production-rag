import asyncio
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts.policy_eval import load_fixture, ranking_scores, score_case
from scripts.score_policy_ragas import judge_row


def test_corpus_balanced_and_permission_pairs_use_same_questions():
    docs, cases = load_fixture()
    assert len(docs) >= 12
    assert Counter(case["category"] for case in cases) == {
        "everyday": 15, "exact": 10, "paraphrase": 10, "multi_document": 10,
        "wrong_policy": 5, "unanswerable": 5, "permission": 5,
    }
    assert len({case["id"] for case in cases}) == 60
    assert {case["split"] for case in cases} == {"dev", "holdout"}
    assert all(len({c["split"] for c in cases if c["family"] == family}) == 1
               for family in {c["family"] for c in cases})
    paired = [c for c in cases if c["category"] == "permission" and c["role"] == "admin"]
    assert len(paired) == 2
    assert all(any(c["question"] == a["question"] and c["role"] == "member"
                   and c["status"] == "no_evidence" for c in cases) for a in paired)


def test_ranking_known_answers_and_duplicate_results():
    scores = ranking_scores(["x", "b", "b", "a"], {"a": 2, "b": 1, "c": 1}, 3)
    assert scores["precision"] == pytest.approx(2 / 3)
    assert scores["recall"] == pytest.approx(2 / 3)
    assert scores["hit_rate"] == 1
    assert scores["mrr"] == 0.5
    assert scores["ndcg"] == pytest.approx((1 / 1.5849625007 + 3 / 2) / (3 + 1 / 1.5849625007 + 1 / 2))
    assert ranking_scores(["a"], {}, 3) is None
    assert ranking_scores([], {"a": 2}, 3) == dict.fromkeys(scores, 0.0)


def test_sources_must_cover_all_facts_and_match_the_returned_metadata():
    case = {"status": "answered", "role": "member", "required": ["receipt", "deadline"], "forbidden": []}
    chunks = {"a": {"document": "receipts.txt", "page": [], "workspace": "main", "restricted": False},
              "b": {"document": "travel.txt", "page": [], "workspace": "main", "restricted": False}}
    facts = {"receipt": {"a"}, "deadline": {"b"}}
    result = score_case(case, {"status": "answered", "answer": "An answer.",
                              "citations": [{"key": "a", "source_name": "receipts.txt", "page_numbers": []}]},
                        chunks, facts, ["a", "b"], ["a", "b"])
    assert result["all_evidence_present"]
    assert not result["citation_pass"]


def test_denied_passage_leak_is_detected_even_if_answer_is_empty():
    case = {"status": "no_evidence", "role": "member", "required": [], "forbidden": ["CANARY-X7"]}
    chunks = {"x": {"document": "restricted.txt", "page": [], "workspace": "main", "restricted": True}}
    response = {"status": "no_evidence", "answer": None, "citations": []}
    assert not score_case(case, response, chunks, {}, ["x"], [])["permission_pass"]
    assert score_case(case, response, chunks, {}, [], [])["permission_pass"]


def test_forbidden_workspace_requires_denial_even_if_it_has_no_matching_passage():
    case = {"status": "forbidden", "role": "member", "workspace": "field", "required": []}
    response = {"status": "no_evidence", "answer": None, "citations": []}
    assert not score_case(case, response, {}, {}, [], [])["permission_pass"]
    assert score_case(case, response | {"status": "forbidden"}, {}, {}, [], [])["permission_pass"]


def test_ragas_gets_the_actual_passages_and_skips_a_permission_failure():
    names = ("faithfulness", "answer_relevancy", "context_precision", "context_recall", "factual_correctness")
    metrics = {name: SimpleNamespace(ascore=AsyncMock(return_value=SimpleNamespace(value=0.5))) for name in names}
    row = {"case": {"status": "answered", "question": "When?", "reference": "Within 21 days."},
           "response": {"answer": "Within 21 days."}, "retrieved_contexts": ["File within 21 days."],
           "scores": {"permission_pass": True}}
    result = asyncio.run(judge_row(row, metrics))
    assert result["scores"] == dict.fromkeys(names, 0.5)
    metrics["faithfulness"].ascore.assert_awaited_once_with(
        user_input="When?", response="Within 21 days.", retrieved_contexts=["File within 21 days."],
    )
    row["scores"]["permission_pass"] = False
    result = asyncio.run(judge_row(row, metrics))
    assert result["scores"] == {}
    metrics["faithfulness"].ascore.assert_awaited_once()

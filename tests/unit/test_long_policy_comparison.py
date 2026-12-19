"""Checks for the separate, multi-passage search comparison."""

from collections import Counter
from pathlib import Path

from app.ingestion.chunking.splitter import _split_text
from scripts.compare_policy_search import MODES, mode_check
from scripts.policy_eval import load_fixture
from scripts.run_policy_baseline import content, norm

FIXTURE = Path("tests/fixtures/search_evaluation/long_policy")


def test_long_policy_fixture_splits_and_keeps_required_passages():
    docs, cases = load_fixture(FIXTURE)
    assert len(docs) >= 9
    assert len(cases) == 12
    indexed_labels = set()
    for doc in docs:
        passages = _split_text(content(doc).decode(), chunk_size=1000, overlap=150)
        assert len(passages) >= 3, doc["file"]
        indexed_labels.update(label for label, text in doc["sections"].items()
                              if any(norm(text) in norm(passage) for passage in passages))
    assert {label for case in cases for label in case["required"]} <= indexed_labels
    assert Counter(case["status"] for case in cases) == {
        "answered": 9, "no_evidence": 2, "forbidden": 1,
    }
    assert any(case["category"] == "multi_document" for case in cases)


def test_complete_comparison_requires_every_case_in_each_of_the_four_modes():
    assert set(MODES.values()) == {(False, False), (True, False), (False, True), (True, True)}
    cases = [{"id": "L01"}, {"id": "L02"}]
    rows = [{"mode": mode, "case": case} for mode in MODES for case in cases]
    assert mode_check(rows, cases)
    assert not mode_check(rows[:-1], cases)
    assert not mode_check(rows + [rows[0]], cases)

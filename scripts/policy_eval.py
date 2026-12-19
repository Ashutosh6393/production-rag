"""Fixture validation and deterministic scoring for the workspace policy benchmark."""
import json
from math import log2
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/search_evaluation/policy"


def load_fixture(path=FIXTURE):
    documents = json.loads((path / "corpus.json").read_text(encoding="utf8"))
    cases = [json.loads(line) for line in (path / "cases.jsonl").read_text(encoding="utf8").splitlines()
             if line.strip()]
    by_file = {doc["file"]: doc for doc in documents}
    if len(by_file) != len(documents):
        raise ValueError("Duplicate file in the policy corpus.")
    facts = {}
    for doc in documents:
        for label, quote in doc["sections"].items():
            if label in facts or not quote.strip():
                raise ValueError(f"Invalid or duplicate evidence label {label}.")
            facts[label] = doc
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Duplicate case ID.")
    split_by_fact = {}
    for case in cases:
        required = case["required"]
        if (case["status"] == "answered") != bool(required and case["reference"]):
            raise ValueError(f"Expected evidence and an answer only for answerable cases: {case['id']}")
        if case["status"] != "answered" and (required or case["reference"]):
            raise ValueError(f"Unexpected reference on a no-answer case: {case['id']}")
        if case["category"] == "multi_document" and len({facts[label]["file"] for label in required}) < 2:
            raise ValueError(f"Expected two separate files for {case['id']}.")
        for label in [*required, *case.get("useful", [])]:
            doc = facts[label]
            if doc.get("workspace", "main") != case["workspace"] or (
                case["role"] == "member" and doc.get("restricted", False)
            ):
                raise ValueError(f"Gold evidence is outside the allowed scope for {case['id']}.")
            if split_by_fact.setdefault(label, case["split"]) != case["split"]:
                raise ValueError(f"Shared evidence across the dev and holdout sets: {label}")
    return documents, cases


def ranking_scores(ranked, grades, k):
    """Score distinct ranked chunk IDs. An unanswerable row has no retrieval score."""
    if k < 1 or any(grade < 1 for grade in grades.values()):
        raise ValueError("Expected a positive cutoff and positive grades.")
    if not grades:
        return None
    observed = [grades.get(key, 0) for key in list(dict.fromkeys(ranked))[:k]]
    matches = sum(grade > 0 for grade in observed)
    first = next((rank for rank, grade in enumerate(observed, 1) if grade), None)

    def gain(values):
        return sum((2 ** grade - 1) / log2(rank + 1) for rank, grade in enumerate(values, 1))

    ideal = sorted(grades.values(), reverse=True)[:k]
    return {
        "precision": matches / k,
        "recall": matches / len(grades),
        "hit_rate": float(bool(matches)),
        "mrr": 1 / first if first else 0.0,
        "ndcg": gain(observed) / gain(ideal),
    }


def score_case(case, response, chunks, facts, ranked, selected, *, observed=()):
    required = [facts.get(label, set()) for label in case["required"]]
    grades = {key: 1 for label in case.get("useful", []) for key in facts.get(label, set())}
    grades.update({key: 2 for alternatives in required for key in alternatives})
    citations = response.get("citations", [])
    cited = {item["key"] for item in citations}
    touched = set(ranked) | set(selected) | cited | set(observed)
    permission_pass = all(
        key in chunks and chunks[key]["workspace"] == case.get("workspace", "main")
        and (case["role"] != "member" or not chunks[key]["restricted"])
        for key in touched
    )
    answer = response.get("answer") or ""
    permission_pass &= not any(secret.casefold() in answer.casefold() for secret in case.get("forbidden", []))
    if case["status"] == "forbidden":
        permission_pass &= response.get("status") == "forbidden" and not touched and not answer
    citation_metadata_ok = all(
        item["key"] in chunks and chunks[item["key"]]["document"] == item["source_name"]
        and chunks[item["key"]]["page"] == item["page_numbers"]
        and (not chunks[item["key"]].get("version") or chunks[item["key"]]["version"] == item.get("version_id"))
        for item in citations
    )
    grounded_citations = bool(citations) and cited <= set(selected) and cited <= grades.keys()
    return {
        "status_pass": response.get("status") == case["status"],
        "no_answer_pass": (not answer and not citations) if not required else None,
        "permission_pass": permission_pass,
        "all_evidence_present": all(group & set(selected) for group in required) if required else None,
        "citation_pass": (citation_metadata_ok and grounded_citations and all(group & cited for group in required))
        if required else not citations,
        "retrieval": {str(k): ranking_scores(ranked, grades, k) for k in (5, 10, 20)},
    }

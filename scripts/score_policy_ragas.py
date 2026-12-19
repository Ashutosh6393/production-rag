"""Score saved policy baseline results with Ragas and write aggregate metrics."""
import argparse
import asyncio
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

from openai import AsyncOpenAI

from app.config import get_settings


async def judge_row(row, metrics):
    case = row["case"]
    if not row["scores"]["permission_pass"] or case["status"] != "answered":
        return {"scores": {}, "errors": {}, "skipped": "no_reference_or_permission_failure"}
    question = case["question"]
    reference = case["reference"]
    response = row["response"].get("answer")
    contexts = row["retrieved_contexts"]
    inputs = {}
    if contexts:
        for name in ("context_precision", "context_recall"):
            inputs[name] = {"user_input": question, "reference": reference, "retrieved_contexts": contexts}
    if response:
        inputs["answer_relevancy"] = {"user_input": question, "response": response}
        inputs["factual_correctness"] = {"response": response, "reference": reference}
        if contexts:
            inputs["faithfulness"] = {"user_input": question, "response": response, "retrieved_contexts": contexts}

    async def score(name, arguments):
        try:
            value = float((await metrics[name].ascore(**arguments)).value)
            if math.isfinite(value):
                return name, value, None
            return name, None, "non_finite_score"
        except Exception as error:  # noqa: BLE001 - One judge failure must not erase the other metrics.
            return name, None, type(error).__name__

    result = await asyncio.gather(*(score(name, args) for name, args in inputs.items()))
    return {"scores": {name: value for name, value, error in result if error is None},
            "errors": {name: error for name, _, error in result if error}}


def summarize(rows):
    samples = defaultdict(list)
    for row in rows:
        for name, value in row["scores"].items():
            if name == "retrieval":
                for k, scores in value.items():
                    if scores is not None:
                        for metric, score in scores.items():
                            samples[f"{metric}@{k}"].append(score)
            elif value is not None:
                samples[name].append(value)
        for name, score in row.get("ragas", {}).get("scores", {}).items():
            samples[name].append(score)
    return {
        "cases": len(rows),
        "median_request_seconds": median(row["seconds"] for row in rows) if rows else None,
        "permission_failures": [row["case"]["id"] for row in rows if not row["scores"]["permission_pass"]],
        "ragas_errors": {row["case"]["id"]: row["ragas"]["errors"]
                         for row in rows if row.get("ragas", {}).get("errors")},
        "metrics": {name: {"mean": mean(values), "count": len(values)} for name, values in sorted(samples.items())},
    }


async def score_file(data, judge_model):
    from ragas.embeddings import OpenAIEmbeddings
    from ragas.llms import llm_factory
    from ragas.metrics.collections import (
        AnswerRelevancy,
        ContextPrecision,
        ContextRecall,
        FactualCorrectness,
        Faithfulness,
    )

    key = get_settings().openai_api_key
    if key is None:
        raise ValueError("Configure OPENAI_API_KEY for Ragas scoring.")
    async with AsyncOpenAI(api_key=key.get_secret_value(), timeout=45) as client:
        llm = llm_factory(judge_model, client=client)
        embeddings = OpenAIEmbeddings(model="text-embedding-3-small", client=client)
        metrics = {
            "faithfulness": Faithfulness(llm=llm),
            "answer_relevancy": AnswerRelevancy(llm=llm, embeddings=embeddings),
            "context_precision": ContextPrecision(llm=llm),
            "context_recall": ContextRecall(llm=llm),
            "factual_correctness": FactualCorrectness(llm=llm, mode="f1"),
        }
        for row in data["rows"]:
            row["ragas"] = await judge_row(row, metrics)
            print(f"{row['case']['id']}  {row['ragas']}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, default=Path(".local/policy-eval/scored.json"))
    parser.add_argument("--judge-model", default="gpt-6.2-sol")
    parser.add_argument("--retrieval-only", action="store_true", help="Summarize without importing or calling Ragas.")
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf8"))
    if not args.retrieval_only:
        asyncio.run(score_file(data, args.judge_model))
        data["judge_model"] = args.judge_model
    rows = data["rows"]
    data["summary"] = summarize(rows)
    data["by_category"] = {key: summarize([row for row in rows if row["case"]["category"] == key])
                           for key in sorted({row["case"]["category"] for row in rows})}
    data["by_split"] = {key: summarize([row for row in rows if row["case"]["split"] == key])
                        for key in sorted({row["case"]["split"] for row in rows})}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")
    print(json.dumps(data["summary"], indent=2))
    if data["summary"]["permission_failures"] or data["summary"]["ragas_errors"]:
        raise SystemExit(1)

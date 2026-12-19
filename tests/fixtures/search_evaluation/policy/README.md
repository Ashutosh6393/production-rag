# Workspace policy evaluation

This is a fictional workplace. The [corpus](corpus.json) contains 16 policies and 49 labelled excerpts. It includes current employee and contractor guides, an old travel policy, two restricted files, and a document in a separate workspace. The [cases](cases.jsonl) contain 60 questions with references, expected outcomes, and source labels.

| Scenario | Questions |
| --- | ---: |
| Everyday lookups | 15 |
| Exact codes and numbers | 10 |
| Paraphrases | 10 |
| Answers requiring multiple documents | 10 |
| Old or wrong policy | 5 |
| No supporting evidence | 5 |
| Document and workspace access | 5 |

The development set contains 40 questions. The held-out set contains 20. Related fact labels stay in the same split. The two paired permission questions use the exact same wording for an admin and a member. The admin has a document grant. The member does not. A fifth access case attempts to read another workspace.

Each case names the required excerpt IDs in `required`. The corpus maps those IDs to the exact text and source file. Rank scoring gives required evidence grade two. The optional `useful` labels get grade one. No-answer rows have no reference passages. The source check expects the right document version and requires citations that cover every required excerpt. These cases use text files, so citations must have no page number. The previous PDF tests remain separate.

## Run the baseline

Run from the project root. Start local Qdrant and configure the OpenAI key. Use a **fresh disposable PostgreSQL database** on this machine, named `policy_eval_...`. The runner rejects non-loopback databases and databases that already contain a workspace. It creates test users and grants. It uses the real upload and search routes with a test identity verifier, so it does not test live Auth0 sign-in. The Qdrant collection and temporary uploads are removed when the runner exits. Drop the disposable database when finished.

```powershell
docker compose up -d qdrant
docker run --detach --rm --name policy-eval-db --publish 127.0.0.1:55439:5432 --env POSTGRES_PASSWORD=policy-eval-only --env POSTGRES_DB=policy_eval_baseline postgres:17-alpine
docker exec policy-eval-db pg_isready -U postgres -d policy_eval_baseline
# Continue once PostgreSQL reports that it accepts connections.
$env:TEST_DATABASE_URL = 'postgresql+asyncpg://postgres:policy-eval-only@127.0.0.1:55439/policy_eval_baseline'
$env:DATABASE_URL = $env:TEST_DATABASE_URL
uv run alembic upgrade head
Remove-Item Env:DATABASE_URL

uv run python -m scripts.run_policy_baseline --output .local/policy-eval/baseline.json
uv run python -m scripts.score_policy_ragas .local/policy-eval/baseline.json --retrieval-only --output .local/policy-eval/retrieval.json
```

Apply the migration successfully before collecting results. Use `--split dev` while tuning. Use `--split holdout` for the final check. The default runs all 60 questions with hybrid search, rewriting and reranking off, and six answer passages. Use `--rewrite` or `--passages 8` for separate comparisons. Use repeated `--case Q01` flags to select cases for a smoke test. Set `--export .local/policy-eval/documents` to write readable policy files without using any services.

The results include Precision@K, Recall@K, Hit Rate@K, MRR@K, and nDCG@K at K=5, 10, and 20. The ranking is the combined search list before the answer budget. Precision divides by K, even when fewer results exist. Recall uses all matching labelled chunks in the current corpus. A separate all-evidence check uses only the passages sent to the answer model. No-answer and blocked cases have no retrieval score. Status, citation coverage, abstention, and access checks are separate.

## Add Ragas scores

Ragas 0.4.4 is an evaluation-only dependency. Install it into a separate directory so its dependencies do not change the application's locked environment.

```powershell
uv pip install --target .local/policy-eval/packages -r requirements-evaluation.txt
$env:PYTHONPATH = (Resolve-Path .local/policy-eval/packages).Path
uv run --no-sync python -m scripts.score_policy_ragas .local/policy-eval/baseline.json --output .local/policy-eval/scored.json
Remove-Item Env:PYTHONPATH
```

The judge scores faithfulness, answer relevancy, context precision, context recall, and factual correctness. It uses the actual passages sent to the answer writer. It skips inapplicable scores and reports the number of scored cases per metric, by split and by category. A failed access check also keeps the row out of Ragas. Both collection and judging make paid OpenAI calls. The corpus is synthetic. Keep real private documents and questions out of this runner unless their use with the configured providers is approved.

## Initial smoke run

Five live cases exercised the pipeline. The app found the required evidence on all three answerable cases. Two passed the strict citation check. The meal-cap answer cited an extra contractor policy, which caused the third citation check to fail. The member's restricted lookup returned no evidence and the separate workspace rejected access.

The judge returned all five scores for each of the three answerable cases. For example, the restricted admin answer quoted the correct escalation code and also named the intended audience. The factual correctness judge scored it zero despite the correct code. See the [full 60-question baseline report](../../../../reports/policy-baseline-2026-12-18.md) for the later run.

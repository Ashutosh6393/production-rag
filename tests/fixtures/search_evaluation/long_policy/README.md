# Long policy search test

This set has ten fictional policies and twelve questions. Each policy splits into three passages with the app's normal settings. Several files use similar terms for different rules. For example, staff, contractors, and an older guide give different travel meal limits.

The nine answerable cases cover changed policies, everyday wording, and facts spread across files. One of those cases gives an admin access to a restricted exercise route. The paired member case should produce no answer. Another case checks a question with no price in the policies. The last case checks that a member cannot search a separate workspace.

## Run the comparison

Use a fresh, empty local PostgreSQL database named `policy_eval_...`. Apply migrations and set `TEST_DATABASE_URL` to its connection string. Use the same disposable setup as the [short policy test](../policy/README.md). Configure OpenAI and use the cached local model described in the [project README](../../../../README.md). An existing copy can be selected with `WORKSPACE_RERANK_MODEL_DIR`.

```powershell
python -m scripts.compare_policy_search
```

The command uploads the files once and runs all twelve questions in four settings. It saves each completed result to `.local/policy-eval/long-comparison.json`. The file records the search text, ranks before and after the local sorter, the six-passage cutoff, the answer, citation checks, access checks, and request times. It also records whether the local sorter applied. Use `--workers 1` for a serial timing run. The default runs up to twelve requests in parallel and gives each request its turn with the local sorter. Its timing data includes that wait.

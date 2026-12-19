# Talk to Doc project status

**The core app works locally. The next phase is getting it ready for people to rely on.** Search evaluation stops at the saved baseline and the longer-policy comparison. The next work is release preparation, service monitoring, and a private staging setup for testing the release before wider use.

This report reflects the current checkout. The master plan and old handoff describe earlier stages. For example, some entries predate background jobs, Word uploads, and separate user accounts.

## What is done

| Area | What works today | Evidence |
| --- | --- | --- |
| App and chat | Talk to Doc can list, upload, and archive files. Chat searches all readable workspace files by default. A one-file option remains. Answers show source files and PDF pages when available. | [App guide](../README.md) · [Workspace search notes](../implementations/phase-15-search-evaluation.md) |
| Accounts and sharing | Auth0 handles sign-in. Admins can invite members, rename a workspace, and grant or remove read access. The API checks workspace membership and document access. A live two-user check confirmed a member could ask about a file after the admin shared it. | [Two-user check](../implementations/phase-18-streamlit-frontend.md#live-shared-document-check) |
| File intake | The app accepts PDF, Word, plain text, and HTML. It enforces a 10 MB limit and a separate PDF page limit. Optional OCR (reading text from scanned images) works on PDF pages without text. | [Upload notes](../implementations/phase-05-upload-and-storage.md) · [Scanned PDF notes](../implementations/phase-08-scanned-pdfs.md) |
| Background processing | Uploads can use private local or S3-compatible storage. A worker processes queued jobs. Temporary download, embedding, and search-write failures can retry within a limit. The app checks search entries before publishing the file for chat. | [Background job notes](../implementations/phase-06-durable-jobs.md) |
| Document cleanup | Archiving hides a file from list and search results. The background sender later removes its stored file and search entries. Live checks covered local files and private storage. | [Cleanup notes](../implementations/phase-14-reconciliation.md#live-cleanup-verification) |
| Search ranking | Workspace search combines word matches and meaning matches. BM25 is the default word scorer. TF-IDF and keyword overlap are available. Query rewriting (rephrasing the search) and reranking (sorting passages again) are optional and off by default. | [Workspace search notes](../implementations/phase-15-search-evaluation.md) |
| Search evaluation | Completed the 60-question baseline, the Ragas replay (automated scoring on saved answers), and the 48-request longer-policy comparison. All 48 permission checks in the longer comparison passed. Each setting gave 8 of 9 complete core answers. | [Evaluation report](policy-baseline-2026-12-18.md) |
| Build and test setup | The app container built and passed its recorded checks. A GitHub Actions workflow runs code checks and tests. The evaluation phase records a full run of 840 passed and 17 skipped. Eight focused tests passed for the newer comparison fixture and runner. | [Build and checks](../implementations/phase-17-ci-and-deployment.md) · [Recorded test results](../implementations/phase-15-search-evaluation.md) |

## What to do next

| Order | Work | Done when |
| ---: | --- | --- |
| 1 | **Close out this work.** Save the evaluation code, fixtures, and report in Git. Keep the raw runs where the team can find them. Check migration `0010` and the old-document word search index on the database the app actually uses. | The work has a commit. The intended database is up to date, and a file uploaded before the migration can be found by an exact term. |
| 2 | **Add service and cost monitoring.** Show whether the worker is processing jobs. Record queue age, failed jobs, search time, and OpenAI usage. Add alerts for a stalled queue or a provider spending limit. | An operator can tell whether a failed upload came from a stopped worker, an unavailable service, or an exhausted provider budget. |
| 3 | **Set up private staging.** Run the web screen, API, worker, and sender together with private storage. Configure HTTPS, sign-in settings, and secrets. Confirm the GitHub checks run on the hosted service. | Two test accounts can sign in, share a file, ask a cited question, remove access, and archive the file on the staging build. |
| 4 | **Prove recovery before wider use.** Back up the database and source files, restore them in a fresh environment, and verify that search data can be restored or rebuilt. Check what happens when a worker stops during an upload. | A restored workspace preserves its files and permissions. Interrupted jobs recover or show a clear failure with an operator action. |
| 5 | **Finish the remaining document and admin controls.** Add a safe way to retry or reprocess a failed file. Support replacing a document while keeping the last good version searchable. Review earlier unused files and search entries. | An admin can recover a failed upload or replace a file without deleting and uploading it by hand. Cleanup preserves anything still in use. |

Before accepting uploads from a wider audience, also plan file scanning, a way to hold suspect files, and stronger limits around parsing. Mixed PDFs with both text and scanned regions still have gaps. [Document processing limits](../implementations/phase-08-scanned-pdfs.md)

## What is still unverified

- The raw results in `.local` are outside Git. The fixture, scoring code, and written reports carry the shared record.
- The evaluation used a disposable database. It confirms the migration and search behavior there. The current app database and its word search backfill were not checked for this report.
- The checkout has a build and test workflow. This review did not verify a hosted workflow run, a deployed staging environment, or a successful restore.
- This was a project review. No new evaluation or test suite was run.

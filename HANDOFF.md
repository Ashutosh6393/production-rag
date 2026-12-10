# Talk to Doc: project handoff

Updated: 10 December 2026. This describes the checkout at commit `d212d31`.

## What this project does

Talk to Doc lets people upload documents and ask questions about them. Answers include sources when the app finds supporting text. It supports PDF, Word (`.docx`), plain text and HTML files.

The app uses Streamlit for the screen, FastAPI for the service, Auth0 for sign-in, PostgreSQL for records, Qdrant for document search, and OpenAI for embeddings and answers. Redis and a worker are available for background processing. Local files are the default storage; private S3-compatible storage is also supported.

This is a working local prototype. It has not been confirmed ready for public production use.

## What is done

### Documents and answers

- Uploads check file types, size and basic file validity. The app saves the original filename and shows its extension and processing state.
- The app extracts text, splits it into chunks, creates embeddings and stores searchable points. It verifies the index before publishing a version.
- Users can select a document, ask a question and see an answer with sources. The user previously confirmed that upload, questions and sources worked in the live app.
- The screen shows activity during upload and search. Background uploads show job status and offer a retry for a failed status check.
- Optional text recognition exists for textless PDF pages. It does not cover mixed text and scanned content on the same page.
- Document access is checked before listing or searching. The screen only lists documents the signed-in person can read, including for workspace admins.

### Accounts and sharing

- Auth0 sign-in, sign-out, workspace membership and one-use invitation codes are connected. Invitations require a verified email address. The screen explains this when sign-in information says the email is unverified.
- Workspace admins can rename the workspace, invite or remove members, change other members' roles, upload documents and manage access to documents they can see. An admin cannot change their own membership.
- Members can see and search documents shared with them. They cannot upload or manage access.
- New document sharing grants are read-only. Existing owner grants and their last-owner protection remain. The service rejects new write or admin grants as well as hiding those choices in the screen.
- The sidebar contains separate controls for invitations, members, workspace settings and document access. Admins select the document and member there. The access list shows emails when available.
- A live two-user check covered invitation acceptance, read access, access removal, member removal and sign-out. It happened before the most recent screen and permission changes. A real verification email and a question asked by the shared user were not checked in that run.

### Operations and tests

- Nine database migrations exist, through `0009_document_cleanup`.
- A background path uses jobs, an outbox (a saved list of work to send), Redis and a worker. It supports job status and some recovery and retry behavior.
- Read-only tools report possible unused local and S3 files. They do not delete files.
- Admins can archive documents through `DELETE /documents/{document_id}`. The watcher removes search data and stored files after active jobs end and a one-hour wait. Database history stays in place. The Streamlit screen has no archive button.
- A GitHub Actions workflow and a non-root API/worker image exist. A previous local image check passed. Hosted deployment and the hosted workflow have not been verified in the project notes.
- The prior full test run passed **781 tests, with 17 skipped**. During this change, the focused regression set passed **152 tests** and Ruff passed. The full suite then had **42 failures, 9 errors, 716 passed and 45 skipped**. Tokenizer data could not download because network access was unavailable. Two Compose checks could not start because Docker was missing. No PostgreSQL integration run was done for the new migration.

## What is left

Suggested order; priorities should be confirmed with the project owner.

1. **Check the current app with two real users.** Restart the API and Streamlit so both load current code. Check the new sidebar layout, workspace rename, filenames, read-only sharing, invitation acceptance after actual email verification, and a member's question with sources. Also check removal of access and sign-out. The latest changes passed automated checks but have not been checked together in a live browser.
2. **Refresh stale planning documents.** `Master-Project-Plan.md` contains older status and next steps. The older `PROJECT_HANDOFF.md` is historical and no longer describes the current checkout. Some entries in `implementations/completed-work.md` also describe earlier stages; later entries supersede them. Reconcile these without claiming untested work is complete.
3. **Finish document lifecycle checks.** Apply migration `0009` to a disposable PostgreSQL database and verify upgrade and rollback. Run the archive and cleanup flow with local files and private S3. Reprocessing and recovery for interrupted work still need design and tests.
4. **Improve search quality and document handling.** Evaluate answers and sources against a representative set of real documents. Improve source details and consider mixed-page OCR (text recognition), parser isolation and file security checks.
5. **Prepare for production only when needed.** Verify hosted checks and deployment. Add backup and restore tests, appropriate access limits, monitoring, alerts, secure transport and service outage tests. Review performance with many documents: the admin access picker currently loads all document pages.
6. **Review access for older data.** New grants are read-only; the change deliberately does not rewrite older stored grants. The latest local count found no active member with an old write or admin grant. Review any other environment before relying on that finding.

## How to run locally

Use PowerShell from the project folder. The owner runs the app manually; do not stop or restart their services without agreement.

1. Install Python 3.13 and `uv`, then run `uv sync` if dependencies are not installed.
2. Configure `.env` and `.streamlit/secrets.toml` privately. Examples and Auth0 callback settings are in [README.md](README.md). Do not place secrets in this handoff or commit them.
3. Start local services with `docker compose up -d`. Docker was reinstalled during this project, so images and containers may need rebuilding.
4. In one terminal, run `uv run python -m app.api`.
5. In another terminal, run `uv run streamlit run frontend/app.py --server.address 127.0.0.1`, then open `http://localhost:8501`.
6. If background processing is enabled, also start the worker and watching sender using the commands in the README. The worker and API must use the same upload storage.

If new screen changes do not appear, restart Streamlit. If a new service feature or document filename is missing, verify the running API was restarted too. An older API process previously caused the screen to show a filename without its extension.

## Important limits and safety notes

- Invitation codes are shown once and must be shared privately. The app does not send invitation emails.
- Invitation acceptance needs the same verified email address used in the invitation. After verifying, the user may need to sign out and in again.
- Admins can manage access only for documents visible to them in the current screen. A workspace admin without a document grant may need separate access before that document appears in their list.
- The latest local check found one active member with read access. Do not infer that other deployments have the same data.
- An Auth0 client secret was shared earlier and the owner reported rotating it. Check that any other shared session secret was also replaced if it is still used. Never copy credentials into chat, code or this document.
- Use a **disposable** PostgreSQL database for integration tests. They create and remove records. Do not point them at a database containing data to keep. Live provider tests can incur charges.

## Where to look

- Screen and sidebar: `frontend/app.py`, `frontend/users.py`.
- Sign-in, workspaces, invitations and sharing: `app/api/auth.py`, `app/api/routes/users.py`, `app/api/invitations.py`, `app/api/sharing.py`.
- Upload and search: `app/api/routes/documents.py`, `app/api/routes/search.py`.
- Processing and jobs: `app/ingestion/`, `app/indexing/`, `app/workers/`.
- Models and migrations: `app/db/`, `migrations/versions/`.
- Setup and test commands: [README.md](README.md). Detailed progress and test history: `implementations/`, especially `phase-18-streamlit-frontend.md`.

Follow the project instructions in `AGENTS.md`: make a short plan, write and run tests before changing code, run them afterward, and record results in the relevant phase file.

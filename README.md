# prod-rag

Local PDF, Word, text, and HTML search and retrieval prototype.

## Start the local services

1. Install Python 3.13 and `uv`, then install project dependencies with `uv sync`.
2. Copy `.env.example` to `.env`. Add your OpenAI key as `OPENAI_API_KEY`. For local-only access, set `LOCAL_API_KEY` to a private random value. For separate accounts, use the managed sign-in settings below instead.
3. Start PostgreSQL, Qdrant, and Redis with `docker compose up -d`.
4. Start the API with `uv run python -m app.api`.
5. Open `http://127.0.0.1:8000/health` for process status or `/health/ready` for service status.

When background processing is enabled, `/health/ready` also checks that Redis responds. This does not check whether a worker is running.

PostgreSQL, Qdrant, and Redis ports are bound to this computer only. Their data stays in Compose volumes. Redis carries work messages when background uploads are enabled. Set `REDIS_HOST_PORT` in `.env` if port 6379 is already in use.

## Start the Streamlit screen

If `.streamlit/secrets.toml` does not exist, copy `.streamlit/secrets.toml.example` to that path and configure one sign-in mode. For local development, set `local_api_key` to the same private value as `LOCAL_API_KEY` in `.env`. Start the API, then run `uv run streamlit run frontend/app.py --server.address 127.0.0.1`. Open `http://localhost:8501`. Local-key mode is only for a private local app, not shared access.

The screen can list documents, upload supported files, and check a background upload. Chat searches all ready, published documents you can read in the selected workspace. The **Search in** picker also lets you pick one document from the current list page. Answers show source filenames and PDF pages when available. The screen shows a message while an upload or answer is running. If a file has a non-ASCII name, rename it before uploading.

Uploads are limited to 10 MB per file in both the screen and API.

For Auth0, use a rotated client secret and a new random cookie secret. Put them privately in `.streamlit/secrets.toml` using the example settings. Put the API audience under `authorize_params`, as shown in the example. Add `http://localhost:8501/oauth2callback` to both the Auth0 application's allowed callback URLs and allowed logout URLs. Also add `http://localhost:8501` to allowed logout URLs. Set both the screen and API to Auth0 mode as described below. Do not commit `secrets.toml` or share its contents.

In Auth0 mode, signed-in people can accept invitation codes. Workspace admins can rename their workspace, upload files, create or cancel invitations, change other members, and grant or remove read access to documents they can see. Members can view and search documents shared with them. Invitation codes are shown once; share them privately. A two-user check covered invitation acceptance, document sharing, removal and sign-out.

## Upload one PDF

Send the PDF bytes to `POST /documents`. Set `Content-Type: application/pdf`, `X-Filename: report.pdf`, and `X-API-Key` to the value in `.env`. The API keeps the file under a generated name and returns its document and version IDs. By default, it processes the PDF before returning.

PDFs can contain up to 1,000 pages. The 10 MB file-size limit still applies.

For a plain UTF-8 text file, use `Content-Type: text/plain` and a filename ending in `.txt`. Text answers cite the source file without a page number. The same upload size limit applies.

For an HTML file, use `Content-Type: text/html` and a filename ending in `.html` or `.htm`. The app reads page text without running scripts or loading remote content. Answers cite the source file without a page number. The same upload size limit applies.

For a Word file, use a `.docx` filename and `Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document`. The app reads the document body and tables. It does not calculate page layout, so citations have no page number. The upload size limit applies, and expanded document text is limited to 10 MB. Password-protected and malformed files are rejected.

## Read scanned PDFs

Text recognition is off by default. To turn it on, set `OCR_ENABLED=true` and set `OCR_TESSDATA_DIR` to a directory containing Tesseract language data. Set `OCR_LANGUAGE=eng` for English, or use installed language codes joined with `+`. The [Tesseract project](https://github.com/tesseract-ocr/tessdata_fast) provides language data. The API and worker need the same settings and data.

The app recognizes pages only when they have no extractable text. It keeps the page number and marks recognized text in its saved details. Recognition is limited to 20 pages per document and 20 million rendered pixels per page. Each page is recognized in a separate process with a 60-second time limit. Pages that contain some text and a scanned image are not fully recognized. Other PDF reading still runs in the app process; this is not a complete operating-system sandbox.

## Search one uploaded PDF

Send `POST /search` with the returned `document_id`, a question, and the same `X-API-Key`. The API searches the document's published version and returns an answer with source pages. If the PDF does not support an answer, `answer` is `null` and `citations` is empty.

```json
{
  "document_id": "<document-id-from-upload>",
  "query": "What is the main policy?"
}
```

The local caller can search PDFs uploaded with the same local API key. Managed sign-in also supports separate users and document sharing.

## Search a workspace

Send `POST /search/workspace` with a JSON body such as `{"query":"What needs approval?"}`. Use the same sign-in headers as for document listing. In Auth0 mode, include the workspace ID. The response contains `answer`, `citations`, and `status`. The status is `answered`, `no_evidence`, or `no_readable_documents`. Each citation includes its document ID, version ID, filename, and any source pages.

Workspace search combines searches by words and by meaning. BM25 is the default word ranker. Reciprocal Rank Fusion combines the two lists using their order.

After updating an existing database, run `uv run alembic upgrade head` and `uv run python -m scripts.backfill_lexical_index`. The database indexes new passages when it saves them. The backfill adds older passages in restartable batches. When a readable passage still needs indexing, workspace search uses its meaning results until backfill catches up.

Set `WORKSPACE_SEARCH_MODE=dense` to use meaning search alone. Set `WORKSPACE_LEXICAL_RANKER=tfidf` or `keyword` to compare word ranking methods. Restart the API after changing settings.

Set `WORKSPACE_QUERY_REWRITE_ENABLED=true` to paraphrase workspace questions before searching. This adds one OpenAI call with the question alone. The answer writer still sees the original question. If the rewrite fails or changes an identifier that contains a number, search uses the original. The option is off by default.

Set `WORKSPACE_ANSWER_PASSAGE_LIMIT=8` to let workspace answers use up to eight passages. The default is six. The total text budget still applies. Restart the API to load the setting.

### Optional local reranking

Reranking reads the question alongside up to 20 of the best workspace matches. It runs on the local CPU and sends no text to a separate service. Chat uses the original result order when the model is busy, unavailable, or too slow. The feature is off by default.

Install FastEmbed as an optional package and download the public model before starting the app.

```powershell
uv pip install "fastembed==0.10.0"
uv run --no-sync python -c "from fastembed.rerank.cross_encoder import TextCrossEncoder; TextCrossEncoder('Xenova/ms-marco-MiniLM-L-6-v2', cache_dir='.local/rerank-model', threads=2, providers=['CPUExecutionProvider'])"
```

Set `WORKSPACE_RERANK_ENABLED=true` and restart the API. Its model loader uses only cached files. The default timeout is three seconds. Use `WORKSPACE_RERANK_CACHE_DIR` for a different cache location. Existing one-file search keeps its original behavior. A normal `uv sync` may remove packages outside the app lockfile, so reinstall the optional package afterward if needed.

For a pre-downloaded copy of the same model, set `WORKSPACE_RERANK_MODEL_DIR` to the folder containing its tokenizer files and `onnx/model.onnx`. The [evaluation script](scripts/evaluate_reranking.py) can use the same folder with `--model-dir`. Run it only against a fresh disposable database via `TEST_DATABASE_URL`. It indexes the three public files listed in the [evaluation cases](tests/fixtures/search_evaluation/reranking_cases.json) and makes live OpenAI calls.

## Managed sign-in

Auth0 mode uses an API access token for each user. Create an Auth0 API with RS256 signing and a `rag:access` permission. Configure `AUTH_MODE=auth0`, `APP_ENVIRONMENT=production`, `AUTH0_DOMAIN`, `AUTH0_AUDIENCE`, `AUTH0_CLIENT_ID`, and `AUTH0_REQUIRED_SCOPE=rag:access`. Remove `LOCAL_API_KEY` in this mode. The API audience must differ from the application client ID. Protect deployed traffic with HTTPS.

Before changing modes, stop API and worker writers and back up the database. Run the first command below to preview setup. Repeat with `--apply` only after checking the result. Use the exact Auth0 issuer and user ID; the default workspace slug is `local`.

```powershell
uv run python -m app.api.bootstrap --issuer 'https://YOUR_DOMAIN/' --subject 'auth0|USER_ID'
uv run python -m app.api.bootstrap --issuer 'https://YOUR_DOMAIN/' --subject 'auth0|USER_ID' --apply
```

The setup moves local user document permissions to that admin. It leaves other workspaces and group permissions alone. It refuses to add a new first admin when one already exists. Run database migrations before setup.

Request an Auth0 API access token with `openid email rag:access` scopes. Send it as `Authorization: Bearer <token>`. Use `GET /me` to find workspace IDs, then send `X-Workspace-ID` with workspace requests. The API provides invitation, member, and document access routes in `/docs`. Invitations are one-use secrets; share them privately with the intended person. The accepting user's Auth0 email must be verified. This project does not provide a sign-in screen or send invitation emails.

## Check a document

Send `GET /documents` with `X-API-Key` to list documents you can read. The list returns up to 25 items by default. Set `limit` from 1 to 100. If `next_after` is present, pass it as `after` to get the next page.

Send `GET /documents/{document_id}` with the same `X-API-Key`. The response includes the title, the published version ID, and the latest version's status and filename. A document you cannot read returns not found. Storage locations and document text are not included.

To archive a document, send `DELETE /documents/{document_id}` with the same API key. In Auth0 mode, send the workspace ID and a bearer token. The caller must be a workspace admin and have READ or ADMIN access. In local mode, the local principal needs ADMIN access. The API hides the document right away and returns HTTP 202. It keeps the database record for history.

In the Streamlit screen, admins can use **Delete** beside a document and confirm the action. The document is hidden right away. Its search entries and stored file are removed later by the watching sender.

The watching sender must be running with `uv run python -m app.workers.dispatch --watch`. After active jobs end and one hour passes, it removes the document's search entries and stored files. Failed removals are tried again. This delay gives an old worker time to finish a search write. Apply database migrations before starting the updated app.

## Search quality evaluation

For search and answer quality, see the [60-question workspace policy baseline](tests/fixtures/search_evaluation/policy/README.md). It has a synthetic corpus, labelled source passages, access checks, ranking metrics, and optional Ragas scoring.

## Database integration tests

These tests create records and require a disposable PostgreSQL database. Never point them at a database containing data you need. Apply migrations to that disposable database, then set `TEST_DATABASE_URL` to its `postgresql+asyncpg` connection URL and run:

```powershell
uv run pytest tests/integration/test_database_transactions.py
```

Without `TEST_DATABASE_URL`, these tests are skipped. Unit tests do not require a running PostgreSQL database.

GitHub runs the code check and tests on pushes and pull requests. Its test database and Redis service are temporary. Live OpenAI and private S3 tests are separate and require their own test settings.

## Build the app image

Run `docker build -t prod-rag:local .` to build the API and worker image. The image runs as a non-root user. Set the required settings through the container environment. Database, Redis, and Qdrant addresses must be reachable from inside the container; `localhost` inside a container refers to that container.

The image starts the API by default. Publish its port only where you need it, for example `-p 127.0.0.1:8000:8000`. Run migrations separately with `alembic upgrade head` before starting the API or worker. Use `celery -A app.workers.tasks:celery_app worker -P solo -Q prod_rag_ingestion` for a worker, and `python -m app.workers.dispatch --watch` for the sender. Supply the same settings and shared upload storage to all three. Mount language data separately if scanned-PDF recognition is enabled.

After upgrading to the search-write ID migration, update the API and workers together. Older app versions cannot search documents published with the new IDs. Do not downgrade the migration while those documents are in use.

The watching sender also cleans search data from tracked old attempts. It checks old attempts again every hour, because a delayed write can arrive after cleanup. The attempt records remain in the database. Attempts created before tracking was added are not cleaned automatically.

The message-delivery test also needs `TEST_REDIS_URL` for a disposable Redis service. It creates and deletes its own queue. Run it with `uv run pytest tests/integration/test_outbox_redis.py` after setting both test URLs.

## Send waiting job messages

Set `CELERY_BROKER_URL` in `.env` to your Redis address. If you change `REDIS_HOST_PORT`, use the same port in this URL. Run `uv run python -m app.workers.dispatch` to send the currently waiting messages. This command stops when none remain. Add `--watch` to keep checking for new messages. It uses the `prod_rag_ingestion` queue. With background uploads enabled, the worker can consume this queue. Watch mode also settles expired jobs. It marks interrupted work failed rather than retrying it.

## Start the local worker

With PostgreSQL, Qdrant, Redis, and the required OpenAI settings available, run:

```powershell
uv run celery -A app.workers.tasks:celery_app worker -P solo -Q prod_rag_ingestion
```

For local files, the worker and API must use the same private upload directory. For S3, they must use the same bucket. The worker is an early local implementation. Queue task errors are retried up to five times. Failed private-file downloads are requeued before processing starts, while job attempts remain. The wait increases by 30 seconds per failed attempt. The watching sender marks expired jobs failed; it does not restart document processing.

## Try background uploads

Set `BACKGROUND_PROCESSING_ENABLED=true` in `.env` and restart the API. Uploading a PDF returns HTTP 202 with a job ID and status `QUEUED`. Start the local worker and run `uv run python -m app.workers.dispatch --watch` to send waiting jobs as they arrive. Check `GET /jobs/{job_id}` with the same `X-API-Key` to see the job status. Search the document after the status is `SUCCEEDED`.

The job status includes the number of attempts and the maximum allowed. For a waiting download retry, `retry_at` is the earliest time another attempt may start. Known error codes indicate a failed download, processing failure, or lost worker. Raw error messages are not returned.

## Operations alerts

Look for `alert=` in the API, worker, and sender logs. Run `uv run python -m app.workers.dispatch --watch` for the upload and worker checks. It checks about every 15 seconds.

| Alert | Default trigger | Where it appears |
| --- | --- | --- |
| `stuck_upload` | A job waits 15 minutes after it becomes eligible, runs for 15 minutes, or loses its claim. A direct upload also trips the alert if its current step has taken 15 minutes. Jobs waiting for a delayed retry use the time that retry becomes eligible. | Sender |
| `worker_stopped` | Background uploads are enabled and no worker for the shared queue has refreshed its signal. Workers write the signal every 15 seconds. It expires after 45 seconds. | Sender |
| `failed_job` | The sender sees a new terminal failure among jobs completed in the last five minutes. | Sender |
| `slow_search` | A workspace or one-file search takes at least 10 seconds. | API |
| `openai_spend_limit` | OpenAI rejects an embedding, answer, or rewrite call with a spending or quota error. | API or worker |

Adjust the thresholds with `MONITOR_STUCK_UPLOAD_SECONDS`, `MONITOR_SLOW_SEARCH_SECONDS`, and `MONITOR_WORKER_HEARTBEAT_SECONDS`. Use the same heartbeat interval for the worker and sender. The worker alert covers loss of the whole queue's worker pool. It cannot tell which worker is missing when others still report. A Redis outage has its own `worker_check_failed` alert.

These alerts go to logs. They contain no question text, file contents, or provider error bodies. The OpenAI alert detects blocked requests. It does not estimate the remaining budget or warn before the provider blocks a request.

This path is experimental. It can use local files or private S3 storage. Interrupted jobs are marked failed by the watching sender. Failures after document processing starts and index cleanup are not retried automatically. The watching sender sends a pending job again if it remains unclaimed for five minutes. This can produce repeated queue messages while a queue is slow; only one worker can claim the job.

The live background test uses the configured OpenAI key and makes paid API calls. Set `TEST_LIVE_OPENAI=1`, `TEST_DATABASE_URL`, and `TEST_REDIS_URL` only for disposable test services, then run `uv run pytest tests/integration/test_live_background.py`. It creates and removes a unique Redis queue and Qdrant collection. To test private storage too, set `TEST_LIVE_S3=1` and the disposable `TEST_S3_*` values; the test removes its own object.

The private S3 storage check needs a disposable private bucket and `TEST_S3_ENDPOINT`, `TEST_S3_BUCKET`, `TEST_S3_ACCESS_KEY`, and `TEST_S3_SECRET_KEY`. Run `uv run pytest tests/integration/test_s3_storage.py`. The test creates and deletes only its own random object.

## Private S3 storage

Local files remain the default. To use S3, create a private bucket and set `S3_BUCKET` in `.env`. Set `S3_REGION` and, for an S3-compatible service, `S3_ENDPOINT_URL`. Set both `S3_ACCESS_KEY` and `S3_SECRET_KEY`, or leave both unset to use the standard AWS credential chain. Keep the bucket private and grant the app only the access it needs.

For local development, an optional SeaweedFS service is available. Create `.local/s3.json` with a unique access key and secret key. Keep this file private; it is ignored by Git. For example, create it once with Python:

```python
import json, secrets
from pathlib import Path

path = Path('.local/s3.json')
path.parent.mkdir(exist_ok=True)
access, secret = secrets.token_hex(16), secrets.token_hex(32)
with path.open('x') as file:
    json.dump({'identities': [{'name': 'local', 'credentials': [{'accessKey': access, 'secretKey': secret}], 'actions': ['Admin', 'Read', 'Write', 'List', 'Tagging']}]}, file)
print('S3_ACCESS_KEY=' + access)
print('S3_SECRET_KEY=' + secret)
```

Copy the printed keys into `.env`. Set `S3_BUCKET=private-documents`, `S3_ENDPOINT_URL=http://127.0.0.1:8333`, and `S3_REGION=us-east-1`. Start the service with `docker compose --profile s3 up -d s3`. Once it is ready, create the bucket once:

```sh
uv run python -c "import boto3; from app.config import get_settings; s = get_settings(); boto3.client('s3', endpoint_url=str(s.s3_endpoint_url), region_name=s.s3_region, aws_access_key_id=s.s3_access_key.get_secret_value(), aws_secret_access_key=s.s3_secret_key.get_secret_value()).create_bucket(Bucket=s.s3_bucket)"
```

The service listens only on this computer. Docker checks whether its status address responds. This does not check bucket access or file writes. Its data stays in a Docker volume across restarts. Removing that volume deletes the stored files. This setup is for local development, not public use.

The API and worker must use the same bucket and settings. Existing local documents remain local. S3 files are downloaded to a temporary directory for processing and removed afterward. If the app stops suddenly, a temporary copy can remain. A failed database save can also leave an unused local file or S3 object; the report commands still only list those files.

To list possible unused local uploads, run `uv run python -m app.storage.audit_local`. To check the configured private S3 bucket, run `uv run python -m app.storage.audit_s3`. The database and the selected storage must be available. The S3 credentials need permission to list the bucket. These commands check generated PDF, Word, text, and HTML files older than one day and do not delete anything. A file can still be in use even if it is listed, for example while an upload is waiting for its database save. Review each file before taking action.

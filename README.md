# prod-rag

Local PDF search and retrieval prototype.

## Start the local services

1. Install Python 3.13 and `uv`, then install project dependencies with `uv sync`.
2. Copy `.env.example` to `.env`. Set `LOCAL_API_KEY` to a private random value and add your OpenAI key as `OPENAI_API_KEY`.
3. Start PostgreSQL and Qdrant with `docker compose up -d`.
4. Start the API with `uv run python -m app.api`.
5. Open `http://127.0.0.1:8000/health` for process status or `/health/ready` for service status.

The database and Qdrant ports are bound to this computer only. Their data stays in Compose volumes.

## Upload one PDF

Send the PDF bytes to `POST /documents`. Set `Content-Type: application/pdf`, `X-Filename: report.pdf`, and `X-API-Key` to the value in `.env`. The API keeps the file under a generated name and returns its document and version IDs.

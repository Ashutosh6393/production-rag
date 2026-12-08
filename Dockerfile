FROM ghcr.io/astral-sh/uv:0.11.28 AS uv

FROM python:3.13-slim AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=0 UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.13-slim
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app
RUN groupadd --system --gid 10001 app && \
    useradd --system --uid 10001 --gid app --no-create-home --home-dir /app app && \
    mkdir -p /app/data/uploads && chown -R app:app /app/data
COPY --from=dependencies /app/.venv /app/.venv
COPY app /app/app
COPY migrations /app/migrations
COPY alembic.ini /app/alembic.ini
USER app
EXPOSE 8000
CMD ["uvicorn", "app.api.app:app", "--host", "0.0.0.0", "--port", "8000"]

import asyncio
import os
import time
from functools import partial
from uuid import uuid4

import pymupdf
import pytest
import redis
from celery.contrib.testing.worker import start_worker
from fastapi.testclient import TestClient
from pydantic import SecretStr

import app.api.app as api_app
from app.config import Settings, get_settings
from app.db.session import Database
from app.vector_store.qdrant.client import QdrantClientManager
from app.workers import tasks
from app.workers.outbox import dispatch_one


def test_live_background_upload_to_cited_answer(monkeypatch, tmp_path):
    if os.environ.get("TEST_LIVE_OPENAI") != "1":
        pytest.skip("Set TEST_LIVE_OPENAI=1 and disposable test service URLs for the live test.")
    database_url = os.environ["TEST_DATABASE_URL"]
    redis_url = os.environ["TEST_REDIS_URL"]
    base = get_settings()
    assert base.openai_api_key and base.openai_api_key.get_secret_value().strip()
    collection = f"codex_e2e_{uuid4().hex}"
    queue = f"live-test-{uuid4().hex}"
    settings = Settings(
        _env_file=None, database_url=database_url, qdrant_url=base.qdrant_url,
        qdrant_api_key=base.qdrant_api_key, qdrant_collection_name=collection,
        openai_api_key=base.openai_api_key, local_api_key=SecretStr("test-live-key"),
        local_upload_directory=tmp_path, background_processing_enabled=True,
        celery_broker_url=SecretStr(redis_url),
    )
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    monkeypatch.setenv("CELERY_BROKER_URL", redis_url)
    monkeypatch.setattr(tasks.celery_app.conf, "broker_url", redis_url)
    redis_client = redis.Redis.from_url(redis_url)
    qdrant = QdrantClientManager(settings)
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), "The magic project code is ORCHID-782.")
    body = pdf.tobytes()
    pdf.close()

    async def dispatch():
        database = Database(settings)
        try:
            async with database.session_factory.begin() as session:
                assert await dispatch_one(session, partial(tasks.celery_app.send_task, queue=queue))
        finally:
            await database.dispose()

    try:
        with start_worker(tasks.celery_app, pool="solo", queues=[queue], perform_ping_check=False, shutdown_timeout=60):  # noqa: SIM117
            with TestClient(api_app.app) as client:
                headers = {"X-API-Key": "test-live-key"}
                upload = client.post("/documents", content=body, headers=headers | {
                    "Content-Type": "application/pdf", "X-Filename": "sample.pdf",
                })
                assert upload.status_code == 202
                data = upload.json()
                asyncio.run(dispatch())
                deadline = time.monotonic() + 180
                while time.monotonic() < deadline:
                    status = client.get(f"/jobs/{data['job_id']}", headers=headers)
                    assert status.status_code == 200
                    state = status.json()["status"]
                    if state in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        break
                    time.sleep(1)
                assert state == "SUCCEEDED", f"Job did not succeed: {state}"
                result = client.post("/search", headers=headers, json={
                    "document_id": data["document_id"], "query": "What is the magic project code?",
                })
                assert result.status_code == 200
                assert "ORCHID-782" in (result.json()["answer"] or "").upper()
                assert result.json()["citations"]
    finally:
        redis_client.delete(queue)
        redis_client.close()
        tasks.celery_app.close()
        try:
            client = qdrant.get_client()
            if client.collection_exists(collection):
                client.delete_collection(collection)
        finally:
            qdrant.close()

import asyncio
import io
import os
import time
import traceback
import zipfile
from functools import partial
from uuid import UUID, uuid4

import pymupdf
import pytest
import redis
from celery.contrib.testing.worker import start_worker
from fastapi.testclient import TestClient
from pydantic import SecretStr

import app.api.app as api_app
from app.config import Settings, get_settings
from app.db.models import DocumentVersion
from app.db.session import Database
from app.storage.s3 import create_s3_storage
from app.vector_store.qdrant.client import QdrantClientManager
from app.workers import tasks
from app.workers.outbox import dispatch_one


@pytest.mark.parametrize("document_type", ["pdf", "txt", "html", "docx", "scan"])
def test_live_background_upload_to_cited_answer(monkeypatch, tmp_path, caplog, document_type):
    if os.environ.get("TEST_LIVE_OPENAI") != "1":
        pytest.skip("Set TEST_LIVE_OPENAI=1 and disposable test service URLs for the live test.")
    if document_type == "scan" and not os.environ.get("TEST_OCR_TESSDATA_DIR"):
        pytest.skip("Set TEST_OCR_TESSDATA_DIR for the scanned PDF test.")
    database_url = os.environ["TEST_DATABASE_URL"]
    redis_url = os.environ["TEST_REDIS_URL"]
    base = get_settings()
    assert base.openai_api_key and base.openai_api_key.get_secret_value().strip()
    collection = f"codex_e2e_{uuid4().hex}"
    queue = f"live-test-{uuid4().hex}"
    live_s3 = os.environ.get("TEST_LIVE_S3") == "1"
    settings = Settings(
        _env_file=None, database_url=database_url, qdrant_url=base.qdrant_url,
        qdrant_api_key=base.qdrant_api_key, qdrant_collection_name=collection, qdrant_timeout_seconds=60,
        openai_api_key=base.openai_api_key, local_api_key=SecretStr("test-live-key"),
        local_upload_directory=tmp_path, background_processing_enabled=True,
        celery_broker_url=SecretStr(redis_url),
        s3_bucket=os.environ["TEST_S3_BUCKET"] if live_s3 else None,
        s3_endpoint_url=os.environ["TEST_S3_ENDPOINT"] if live_s3 else None,
        s3_access_key=SecretStr(os.environ["TEST_S3_ACCESS_KEY"]) if live_s3 else None,
        s3_secret_key=SecretStr(os.environ["TEST_S3_SECRET_KEY"]) if live_s3 else None,
        ocr_enabled=document_type == "scan",
        ocr_tessdata_dir=os.environ.get("TEST_OCR_TESSDATA_DIR") if document_type == "scan" else None,
    )
    monkeypatch.setattr(api_app, "get_settings", lambda: settings)
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    monkeypatch.setenv("CELERY_BROKER_URL", redis_url)
    monkeypatch.setattr(tasks.celery_app.conf, "broker_url", redis_url)
    processing_errors = []
    original_process_job = tasks.process_job

    async def record_failure(*args, **kwargs):
        try:
            return await original_process_job(*args, **kwargs)
        except Exception as error:
            processing_errors.append((type(error).__name__, [(frame.name, frame.lineno) for frame in traceback.extract_tb(error.__traceback__)]))
            raise

    monkeypatch.setattr(tasks, "process_job", record_failure)
    redis_client = redis.Redis.from_url(redis_url)
    qdrant = QdrantClientManager(settings)
    if document_type == "pdf":
        pdf = pymupdf.open()
        pdf.new_page().insert_text((72, 72), "The magic project code is ORCHID-782.")
        body = pdf.tobytes()
        pdf.close()
    elif document_type == "scan":
        with pymupdf.open() as original:
            page = original.new_page(width=600, height=180)
            page.insert_text((30, 95), "The magic project code is ORCHID-782.", fontsize=22)
            image = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
            with pymupdf.open() as scanned:
                scanned.new_page(width=600, height=180).insert_image(pymupdf.Rect(0, 0, 600, 180), pixmap=image)
                body = scanned.tobytes()
    elif document_type == "txt":
        body = b"The magic project code is ORCHID-782."
    elif document_type == "html":
        body = b"<html><body><p>The magic project code is ORCHID-782.</p></body></html>"
    else:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>The magic project code is ORCHID-782.</w:t></w:r></w:p></w:body></w:document>')
        body = buffer.getvalue()

    source_reference = None

    async def dispatch():
        nonlocal source_reference
        database = Database(settings)
        try:
            async with database.session_factory.begin() as session:
                if live_s3:
                    version = await session.get(DocumentVersion, UUID(data["version_id"]))
                    source_reference = version.source_object_key
                    assert source_reference.startswith(f"s3://{settings.s3_bucket}/")
                assert await dispatch_one(session, partial(tasks.celery_app.send_task, queue=queue))
        finally:
            await database.dispose()

    try:
        with start_worker(tasks.celery_app, pool="solo", queues=[queue], perform_ping_check=False, shutdown_timeout=60):  # noqa: SIM117
            with TestClient(api_app.app) as client:
                headers = {"X-API-Key": "test-live-key"}
                extension = "pdf" if document_type == "scan" else document_type
                upload = client.post("/documents", content=body, headers=headers | {
                    "Content-Type": {"pdf": "application/pdf", "scan": "application/pdf", "txt": "text/plain", "html": "text/html",
                                     "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}[document_type],
                    "X-Filename": f"sample.{extension}",
                })
                assert upload.status_code == 202, caplog.text
                data = upload.json()
                if live_s3:
                    assert not list(tmp_path.glob(f"*.{extension}"))
                asyncio.run(dispatch())
                deadline = time.monotonic() + 180
                while time.monotonic() < deadline:
                    status = client.get(f"/jobs/{data['job_id']}", headers=headers)
                    assert status.status_code == 200
                    state = status.json()["status"]
                    if state in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        break
                    time.sleep(1)
                assert state == "SUCCEEDED", f"Job did not succeed: {state}; errors: {processing_errors}\n{caplog.text}"
                result = client.post("/search", headers=headers, json={
                    "document_id": data["document_id"], "query": "What is the magic project code?",
                })
                assert result.status_code == 200
                assert "ORCHID-782" in (result.json()["answer"] or "").upper()
                assert result.json()["citations"]
                assert result.json()["citations"][0]["page_numbers"] == ([1] if document_type in {"pdf", "scan"} else [])
    finally:
        try:
            redis_client.delete(queue)
            redis_client.close()
            tasks.celery_app.close()
        finally:
            try:
                if source_reference is not None:
                    storage = create_s3_storage(settings)
                    try:
                        storage.delete(storage.key_from_reference(source_reference))
                    finally:
                        storage.close()
            finally:
                try:
                    client = qdrant.get_client()
                    try:
                        if client.collection_exists(collection):
                            client.delete_collection(collection)
                    except Exception as error:
                        error.add_note(f"Temporary test collection may need removal: {collection}")
                        raise
                finally:
                    qdrant.close()

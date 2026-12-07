from pathlib import Path
from unittest.mock import Mock

import pytest

from app.storage.s3 import S3Storage

KEY = "a" * 32 + ".pdf"


def test_upload_uses_private_bucket_and_refuses_overwrite():
    client = Mock()
    storage = S3Storage(client, "private-documents")
    storage.put(KEY, b"%PDF-test")
    client.put_object.assert_called_once_with(
        Bucket="private-documents", Key=KEY, Body=b"%PDF-test", ContentType="application/pdf", IfNoneMatch="*"
    )


@pytest.mark.parametrize("bucket", ["", " ", None])
def test_storage_rejects_missing_bucket(bucket):
    with pytest.raises(ValueError):
        S3Storage(Mock(), bucket)


@pytest.mark.parametrize("key", ["../secret.pdf", "/tmp/file.pdf", "report.pdf", "a" * 32 + ".exe", "A" * 32 + ".pdf"])
def test_storage_rejects_untrusted_keys(key):
    client = Mock()
    storage = S3Storage(client, "private-documents")
    with pytest.raises(ValueError, match="key"):
        storage.put(key, b"data")
    with pytest.raises(ValueError, match="key"):
        storage.delete(key)
    with pytest.raises(ValueError, match="key"), storage.materialize(key):
        pass
    client.assert_not_called()
    client.put_object.assert_not_called()
    client.delete_object.assert_not_called()
    client.download_fileobj.assert_not_called()


def test_text_upload_and_temporary_copy_keep_text_format():
    client = Mock()
    client.download_fileobj.side_effect = lambda bucket, key, file: file.write(b"private text")
    storage = S3Storage(client, "private-documents")
    key = "a" * 32 + ".txt"
    storage.put(key, b"private text")
    client.put_object.assert_called_once_with(
        Bucket="private-documents", Key=key, Body=b"private text", ContentType="text/plain", IfNoneMatch="*"
    )
    assert storage.key_from_reference(storage.reference(key)) == key
    with storage.materialize(key) as path:
        assert path.suffix == ".txt"
        assert path.read_bytes() == b"private text"
    assert not path.exists()


def test_html_upload_and_temporary_copy_keep_html_format():
    client = Mock()
    client.download_fileobj.side_effect = lambda bucket, key, file: file.write(b"<p>private</p>")
    storage = S3Storage(client, "private-documents")
    key = "a" * 32 + ".html"
    storage.put(key, b"<p>private</p>")
    client.put_object.assert_called_once_with(
        Bucket="private-documents", Key=key, Body=b"<p>private</p>", ContentType="text/html", IfNoneMatch="*"
    )
    with storage.materialize(key) as path:
        assert path.suffix == ".html"
        assert path.read_bytes() == b"<p>private</p>"


def test_docx_upload_and_temporary_copy_keep_word_format():
    client = Mock()
    client.download_fileobj.side_effect = lambda bucket, key, file: file.write(b"private word document")
    storage = S3Storage(client, "private-documents")
    key = "a" * 32 + ".docx"
    storage.put(key, b"private word document")
    client.put_object.assert_called_once_with(
        Bucket="private-documents", Key=key, Body=b"private word document",
        ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document", IfNoneMatch="*"
    )
    with storage.materialize(key) as path:
        assert path.suffix == ".docx"
        assert path.read_bytes() == b"private word document"


def test_download_creates_and_removes_a_temporary_copy():
    client = Mock()
    client.download_fileobj.side_effect = lambda bucket, key, file: file.write(b"private content")
    storage = S3Storage(client, "private-documents")
    with storage.materialize(KEY) as path:
        assert isinstance(path, Path)
        assert path.read_bytes() == b"private content"
        temporary_dir = path.parent
    assert not path.exists()
    assert not temporary_dir.exists()
    client.download_fileobj.assert_called_once()


def test_download_failure_removes_partial_copy():
    client = Mock()
    paths = []

    def fail(bucket, key, file):
        paths.append(Path(file.name))
        file.write(b"partial")
        raise RuntimeError("storage unavailable")

    client.download_fileobj.side_effect = fail
    storage = S3Storage(client, "private-documents")
    with pytest.raises(RuntimeError, match="storage unavailable"), storage.materialize(KEY):
        pass
    assert len(paths) == 1
    assert not paths[0].exists()
    assert not paths[0].parent.exists()


def test_delete_targets_only_the_requested_object():
    client = Mock()
    S3Storage(client, "private-documents").delete(KEY)
    client.delete_object.assert_called_once_with(Bucket="private-documents", Key=KEY)


def test_upload_errors_propagate():
    client = Mock()
    client.put_object.side_effect = RuntimeError("storage unavailable")
    with pytest.raises(RuntimeError, match="storage unavailable"):
        S3Storage(client, "private-documents").put(KEY, b"data")


def test_default_settings_do_not_create_an_s3_client(monkeypatch):
    from app.config import Settings
    from app.storage.s3 import create_s3_storage

    client = Mock()
    monkeypatch.setattr("app.storage.s3.boto3.client", client)
    assert create_s3_storage(Settings(_env_file=None)) is None
    client.assert_not_called()


def test_configured_storage_uses_endpoint_region_and_secret_keys(monkeypatch):
    from app.config import Settings
    from app.storage.s3 import create_s3_storage

    client = Mock()
    make_client = Mock(return_value=client)
    monkeypatch.setattr("app.storage.s3.boto3.client", make_client)
    settings = Settings(_env_file=None, s3_bucket="private-documents", s3_endpoint_url="http://127.0.0.1:8333",
                        s3_region="us-east-1", s3_access_key="access-secret", s3_secret_key="secret-secret")
    storage = create_s3_storage(settings)
    assert storage is not None
    assert "access-secret" not in repr(settings) and "secret-secret" not in repr(settings)
    assert make_client.call_args.args == ("s3",)
    assert make_client.call_args.kwargs["endpoint_url"] == "http://127.0.0.1:8333/"
    assert make_client.call_args.kwargs["region_name"] == "us-east-1"
    assert make_client.call_args.kwargs["aws_access_key_id"] == "access-secret"
    assert make_client.call_args.kwargs["aws_secret_access_key"] == "secret-secret"
    storage.close()
    client.close.assert_called_once()


def test_s3_key_pair_must_be_complete(monkeypatch):
    from app.config import Settings
    from app.storage.s3 import create_s3_storage

    make_client = Mock()
    monkeypatch.setattr("app.storage.s3.boto3.client", make_client)
    settings = Settings(_env_file=None, s3_bucket="private-documents", s3_access_key="access-only")
    with pytest.raises(ValueError, match="both"):
        create_s3_storage(settings)
    make_client.assert_not_called()


def test_blank_s3_bucket_is_rejected_before_creating_a_client(monkeypatch):
    from app.config import Settings
    from app.storage.s3 import create_s3_storage

    make_client = Mock()
    monkeypatch.setattr("app.storage.s3.boto3.client", make_client)
    with pytest.raises(ValueError, match="bucket"):
        create_s3_storage(Settings(_env_file=None, s3_bucket="   "))
    make_client.assert_not_called()


def test_source_reference_is_scoped_to_the_configured_bucket():
    storage = S3Storage(Mock(), "private-documents")
    reference = storage.reference(KEY)
    assert reference == f"s3://private-documents/{KEY}"
    assert storage.key_from_reference(reference) == KEY


@pytest.mark.parametrize("reference", [
    "s3://other/" + KEY,
    "s3://private-documents/../secret.pdf",
    "s3://private-documents/" + KEY + "?x=1",
    "https://private-documents/" + KEY,
])
def test_source_reference_rejects_wrong_bucket_or_invalid_key(reference):
    storage = S3Storage(Mock(), "private-documents")
    with pytest.raises(ValueError):
        storage.key_from_reference(reference)


def test_async_processing_keeps_file_until_work_stops_after_cancellation():
    import asyncio

    client = Mock()
    client.download_fileobj.side_effect = lambda bucket, key, file: file.write(b"private")
    storage = S3Storage(client, "private-documents")

    async def scenario():
        started = asyncio.Event()
        finish = asyncio.Event()
        paths = []

        async def process(path):
            paths.append(path)
            started.set()
            await finish.wait()
            assert path.read_bytes() == b"private"

        task = asyncio.create_task(storage.process_materialized(KEY, process))
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        await asyncio.sleep(0.02)
        assert paths[0].exists()
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not paths[0].exists()
        assert not paths[0].parent.exists()

    asyncio.run(scenario())


def test_async_processing_cleans_file_after_processor_error():
    import asyncio

    client = Mock()
    client.download_fileobj.side_effect = lambda bucket, key, file: file.write(b"private")
    storage = S3Storage(client, "private-documents")
    paths = []

    async def process(path):
        paths.append(path)
        raise RuntimeError("processor failed")

    with pytest.raises(RuntimeError, match="processor failed"):
        asyncio.run(storage.process_materialized(KEY, process))
    assert not paths[0].exists()
    assert not paths[0].parent.exists()


def test_cancellation_during_download_waits_and_removes_the_copy():
    import asyncio
    import threading

    client = Mock()
    started = threading.Event()
    finish = threading.Event()
    paths = []

    def download(bucket, key, file):
        paths.append(Path(file.name))
        file.write(b"partial")
        started.set()
        assert finish.wait(5)

    client.download_fileobj.side_effect = download
    storage = S3Storage(client, "private-documents")

    async def scenario():
        process = Mock()
        task = asyncio.create_task(storage.process_materialized(KEY, process))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.02)
        assert paths[0].exists()
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not paths[0].exists()
        assert not paths[0].parent.exists()
        process.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("bucket", ["ab", "BadBucket", "bad/bucket", "bad?bucket", "bad@bucket"])
def test_storage_rejects_invalid_bucket_names(bucket):
    with pytest.raises(ValueError, match="bucket"):
        S3Storage(Mock(), bucket)


def test_repeated_cancellation_waits_for_processor_before_cleanup():
    import asyncio

    client = Mock()
    client.download_fileobj.side_effect = lambda bucket, key, file: file.write(b"private")
    storage = S3Storage(client, "private-documents")

    async def scenario():
        started, finish = asyncio.Event(), asyncio.Event()
        paths = []

        async def process(path):
            paths.append(path)
            started.set()
            await finish.wait()
            assert path.read_bytes() == b"private"

        task = asyncio.create_task(storage.process_materialized(KEY, process))
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.02)
        assert paths[0].exists()
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not paths[0].exists()

    asyncio.run(scenario())


def test_repeated_cancellation_waits_for_download_before_cleanup():
    import asyncio
    import threading

    client = Mock()
    started, finish = threading.Event(), threading.Event()
    paths = []

    def download(bucket, key, file):
        paths.append(Path(file.name))
        file.write(b"partial")
        started.set()
        assert finish.wait(5)

    client.download_fileobj.side_effect = download
    storage = S3Storage(client, "private-documents")

    async def scenario():
        task = asyncio.create_task(storage.process_materialized(KEY, Mock()))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.02)
        assert paths[0].exists()
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not paths[0].exists()

    asyncio.run(scenario())

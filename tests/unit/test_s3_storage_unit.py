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


@pytest.mark.parametrize("key", ["../secret.pdf", "/tmp/file.pdf", "report.pdf", "a" * 32 + ".txt", "A" * 32 + ".pdf"])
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

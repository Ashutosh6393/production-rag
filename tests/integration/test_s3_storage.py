import os
from uuid import uuid4

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError

from app.storage.s3 import S3Storage


def test_s3_upload_download_and_overwrite_guard():
    endpoint = os.environ.get("TEST_S3_ENDPOINT")
    bucket = os.environ.get("TEST_S3_BUCKET")
    access_key = os.environ.get("TEST_S3_ACCESS_KEY")
    secret_key = os.environ.get("TEST_S3_SECRET_KEY")
    if not all((endpoint, bucket, access_key, secret_key)):
        pytest.skip("Set TEST_S3_* values to a disposable private S3 test bucket.")
    client = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=access_key,
                          aws_secret_access_key=secret_key, region_name="us-east-1")
    storage = S3Storage(client, bucket)
    key = f"{uuid4().hex}.pdf"
    created = False
    try:
        storage.put(key, b"%PDF-test document")
        created = True
        anonymous = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1",
                                 config=Config(signature_version=UNSIGNED))
        try:
            with pytest.raises(ClientError):
                anonymous.get_object(Bucket=bucket, Key=key)
        finally:
            anonymous.close()
        with pytest.raises(ClientError):
            storage.put(key, b"replacement")
        with storage.materialize(key) as path:
            assert path.read_bytes() == b"%PDF-test document"
            temp_path = path
        assert not temp_path.exists()
    finally:
        if created:
            storage.delete(key)
        client.close()


def test_configured_s3_client_can_upload_and_download():
    from pydantic import SecretStr

    from app.config import Settings
    from app.storage.s3 import create_s3_storage

    endpoint = os.environ.get("TEST_S3_ENDPOINT")
    bucket = os.environ.get("TEST_S3_BUCKET")
    access_key = os.environ.get("TEST_S3_ACCESS_KEY")
    secret_key = os.environ.get("TEST_S3_SECRET_KEY")
    if not all((endpoint, bucket, access_key, secret_key)):
        pytest.skip("Set TEST_S3_* values to a disposable private S3 test bucket.")
    settings = Settings(_env_file=None, s3_bucket=bucket, s3_endpoint_url=endpoint,
                        s3_access_key=SecretStr(access_key), s3_secret_key=SecretStr(secret_key))
    storage = create_s3_storage(settings)
    key = f"{uuid4().hex}.pdf"
    created = False
    try:
        storage.put(key, b"%PDF-configured client")
        created = True
        with storage.materialize(key) as path:
            assert path.read_bytes() == b"%PDF-configured client"
    finally:
        if created:
            storage.delete(key)
        storage.close()

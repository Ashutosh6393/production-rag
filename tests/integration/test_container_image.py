import json
import os
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.request

import pytest


@pytest.fixture
def image():
    name = os.environ.get("TEST_CONTAINER_IMAGE")
    if not name:
        pytest.skip("Set TEST_CONTAINER_IMAGE to a disposable built image.")
    result = subprocess.run(["docker", "image", "inspect", name], capture_output=True, check=False)
    assert result.returncode == 0, "The test image does not exist."
    return name


def test_image_has_runtime_without_local_secrets(image):
    code = """import os,sys
from pathlib import Path
import app.api.app, app.workers.tasks, pymupdf
assert sys.version_info[:2] == (3,13)
assert os.getuid() != 0
assert Path('/app/alembic.ini').is_file()
assert Path('/app/migrations/versions').is_dir()
assert Path('/app/app/ingestion/parsers/ocr_worker.py').is_file()
assert os.access('/app/data/uploads', os.W_OK)
assert not Path('/app/.env').exists()
assert not Path('/app/.local').exists()
assert not Path('/app/.git').exists()
"""
    subprocess.run(["docker", "run", "--rm", "--entrypoint", "python", image, "-c", code], check=True)


def test_image_serves_liveness(image):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    name = "codex-image-test-" + secrets.token_hex(5)
    try:
        subprocess.run(["docker", "run", "-d", "--name", name, "-p", f"127.0.0.1:{port}:8000",
                        "-e", "DATABASE_URL=postgresql+asyncpg://test:test@127.0.0.1/test",
                        "-e", "LOCAL_API_KEY=container-test-key", image], check=True, capture_output=True)
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as response:
                    assert json.load(response) == {"status": "ok"}
                    break
            except (OSError, urllib.error.URLError):
                time.sleep(1)
        else:
            pytest.fail("The test container did not serve liveness.")
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)

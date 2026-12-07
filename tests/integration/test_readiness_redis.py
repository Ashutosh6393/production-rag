import asyncio
import json
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr

from app.api.app import readiness
from app.config import Settings


def test_background_readiness_checks_real_redis():
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_REDIS_URL to a disposable Redis service.")

    @asynccontextmanager
    async def connect():
        yield SimpleNamespace(execute=AsyncMock())

    async def check(broker_url):
        state = SimpleNamespace(
            settings=Settings(_env_file=None, background_processing_enabled=True, celery_broker_url=SecretStr(broker_url)),
            database=SimpleNamespace(engine=SimpleNamespace(connect=connect)),
            qdrant=SimpleNamespace(health_check=Mock(return_value=True)),
        )
        return await readiness(SimpleNamespace(app=SimpleNamespace(state=state)))

    healthy = asyncio.run(check(url))
    assert healthy.status_code == 200
    assert json.loads(healthy.body)["services"]["redis"] == "ready"
    down = asyncio.run(check("redis://127.0.0.1:1/0"))
    assert down.status_code == 503
    assert json.loads(down.body)["services"]["redis"] == "unavailable"

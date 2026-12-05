import json
import os
import subprocess


def test_redis_compose_configuration_is_local_and_persistent():
    env = os.environ | {"REDIS_HOST_PORT": "16379"}
    result = subprocess.run(
        ["docker", "compose", "config", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    config = json.loads(result.stdout)
    redis = config["services"]["redis"]
    assert redis["ports"][0]["host_ip"] == "127.0.0.1"
    assert redis["ports"][0]["published"] == "16379"
    assert redis["ports"][0]["target"] == 6379
    assert any(volume["type"] == "volume" and volume["target"] == "/data" for volume in redis["volumes"])
    assert "redis-cli" in " ".join(redis["healthcheck"]["test"])

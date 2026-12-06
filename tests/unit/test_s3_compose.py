import json
import os
import subprocess


def test_s3_compose_is_opt_in_private_and_persistent():
    result = subprocess.run(
        ["docker", "compose", "--profile", "s3", "config", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ | {"S3_HOST_PORT": "18333"},
    )
    config = json.loads(result.stdout)
    storage = config["services"]["s3"]
    assert "s3" in storage["profiles"]
    assert storage["ports"][0]["host_ip"] == "127.0.0.1"
    assert storage["ports"][0]["published"] == "18333"
    assert storage["ports"][0]["target"] == 8333
    assert any(v["type"] == "volume" and v["target"] == "/data" for v in storage["volumes"])
    assert any(v["target"] == "/etc/seaweedfs/s3.json" and v["read_only"] for v in storage["volumes"])
    assert "-s3.config=/etc/seaweedfs/s3.json" in storage["command"]
    health = storage["healthcheck"]
    assert health["test"] == ["CMD", "curl", "--fail", "--silent", "--max-time", "3", "http://127.0.0.1:8333/status"]
    assert health["interval"] == "5s"
    assert health["timeout"] == "4s"
    assert health["retries"] == 12

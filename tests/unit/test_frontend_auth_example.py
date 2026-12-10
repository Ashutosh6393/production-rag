import tomllib
from pathlib import Path


def test_auth0_example_requests_api_audience_and_scope():
    text = Path(".streamlit/secrets.toml.example").read_text(encoding="utf-8")
    auth = text[text.index("# [auth]"):]
    settings = tomllib.loads("\n".join(line.removeprefix("# ") for line in auth.splitlines()))
    provider = settings["auth"]["auth0"]
    assert provider["authorize_params"]["audience"] == "https://your-api-identifier"
    assert "rag:access" in provider["client_kwargs"]["scope"].split()
    assert settings["auth"]["expose_tokens"] == "access"

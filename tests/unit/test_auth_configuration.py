import pytest
from pydantic import ValidationError

from app.config import Settings


def test_local_development_defaults_remain_available():
    settings = Settings(_env_file=None)
    assert settings.auth_mode == "local" and settings.app_environment == "development"


def test_production_rejects_local_authentication():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_environment="production", auth_mode="local")


def test_auth0_mode_requires_safe_complete_configuration():
    values = {"auth_mode": "auth0", "app_environment": "production", "auth0_domain": "example.us.auth0.com",
              "auth0_audience": "https://api.example/", "auth0_client_id": "client-123", "auth0_required_scope": "rag:access"}
    settings = Settings(_env_file=None, **values)
    assert settings.auth0_domain == "example.us.auth0.com"
    for changed in ({"auth0_domain": None}, {"auth0_domain": "http://example.us.auth0.com"},
                    {"auth0_domain": "evil.example/path"}, {"auth0_audience": None},
                    {"auth0_client_id": None}, {"auth0_required_scope": ""},
                    {"auth0_audience": "client-123"}, {"local_api_key": "local-secret"}):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **(values | changed))


def test_auth0_route_wiring_uses_the_configured_verifier():
    from app.api.app import app, validate_auth_startup

    settings = Settings(_env_file=None, auth_mode="auth0", app_environment="production",
                        auth0_domain="example.us.auth0.com", auth0_audience="https://api.example/",
                        auth0_client_id="client-123", auth0_required_scope="rag:access")
    verifier = validate_auth_startup(settings)
    assert verifier.issuer == "https://example.us.auth0.com/"
    assert verifier.audience == "https://api.example/"
    assert verifier.required_scope == "rag:access"
    assert "/me" in app.openapi()["paths"]

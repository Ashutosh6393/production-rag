from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def keys():
    from cryptography.hazmat.primitives.asymmetric import rsa

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private, private.public_key()


def token(private, *, kid="test", **changes):
    import jwt

    now = datetime.now(UTC)
    payload = {"iss": "https://example.us.auth0.com/", "aud": "https://api.example/", "sub": "auth0|123",
               "exp": now + timedelta(minutes=5), "iat": now, "scope": "openid rag:access"}
    payload.update(changes)
    return jwt.encode(payload, private, algorithm="RS256", headers={"kid": kid})


def verifier(public):
    from app.api.auth import Auth0TokenVerifier

    client = Mock()
    client.get_signing_key_from_jwt.return_value = SimpleNamespace(key=public)
    return Auth0TokenVerifier(issuer="https://example.us.auth0.com/", audience="https://api.example/",
                              required_scope="rag:access", key_client=client)


def test_valid_auth0_token_returns_issuer_and_subject(keys):
    private, public = keys
    identity = verifier(public).verify(token(private))
    assert identity.issuer == "https://example.us.auth0.com/" and identity.subject == "auth0|123"


@pytest.mark.parametrize("changes", [
    {"iss": "https://other/"}, {"aud": "client-id"}, {"sub": ""}, {"sub": None},
    {"exp": datetime(2000, 1, 1, tzinfo=UTC)}, {"nbf": datetime.now(UTC) + timedelta(hours=1)},
    {"scope": "openid"}, {"scope": None}, {"exp": None}, {"iat": None},
])
def test_invalid_claims_are_rejected(keys, changes):
    from app.api.auth import InvalidAccessToken

    private, public = keys
    with pytest.raises(InvalidAccessToken):
        verifier(public).verify(token(private, **changes))


def test_bad_signature_and_key_service_failure_are_safe(keys):
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.api.auth import InvalidAccessToken, TokenKeysUnavailable

    private, public = keys
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(InvalidAccessToken):
        verifier(public).verify(token(other))
    checker = verifier(public)
    checker.key_client.get_signing_key_from_jwt.side_effect = OSError("private key server details")
    with pytest.raises(TokenKeysUnavailable) as caught:
        checker.verify(token(private))
    assert "private key server details" not in str(caught.value)


def test_unsupported_algorithms_and_unknown_keys_are_rejected(keys):
    import jwt
    from jwt.exceptions import PyJWKClientError

    from app.api.auth import InvalidAccessToken

    private, public = keys
    checker = verifier(public)
    with pytest.raises(InvalidAccessToken):
        checker.verify(jwt.encode({"sub": "auth0|123"}, "x" * 32, algorithm="HS256", headers={"kid": "test"}))
    checker.key_client.get_signing_key_from_jwt.side_effect = PyJWKClientError("unknown key")
    with pytest.raises(InvalidAccessToken):
        checker.verify(token(private))


@pytest.mark.parametrize("issuer", ["http://example.com/", "https://example.com", "https://evil@example.com/",
                                     "https://example.com/path/", "https://example.com/?q=1"])
def test_untrusted_issuer_configuration_is_rejected(issuer):
    from app.api.auth import Auth0TokenVerifier

    with pytest.raises(ValueError):
        Auth0TokenVerifier(issuer=issuer, audience="api", required_scope="rag:access")


def test_key_rotation_refreshes_once_and_applies_cooldown(keys):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.api.auth import Auth0TokenVerifier, InvalidAccessToken

    first, first_public = keys
    second = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    first_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(first_public, as_dict=True) | {"kid": "first", "use": "sig"}
    second_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(second.public_key(), as_dict=True) | {"kid": "second", "use": "sig"}
    client = jwt.PyJWKClient("https://example.us.auth0.com/.well-known/jwks.json", cooldown_duration=30)
    client.fetch_data = Mock(side_effect=[{"keys": [first_jwk]}, {"keys": [second_jwk]}])
    checker = Auth0TokenVerifier(issuer="https://example.us.auth0.com/", audience="https://api.example/",
                                 required_scope="rag:access", key_client=client)
    assert checker.verify(token(first, kid="first")).subject == "auth0|123"
    assert checker.verify(token(second, kid="second")).subject == "auth0|123"
    with pytest.raises(InvalidAccessToken):
        checker.verify(token(first, kid="unknown"))
    assert client.fetch_data.call_count == 2

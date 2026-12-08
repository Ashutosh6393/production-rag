from dataclasses import dataclass
from urllib.parse import urlsplit

import jwt
from jwt import PyJWKClient
from jwt.exceptions import InvalidTokenError, PyJWKClientConnectionError, PyJWKClientError


class InvalidAccessToken(ValueError):
    """The supplied access token is not valid for this API."""


class TokenKeysUnavailable(RuntimeError):
    """The trusted signing keys cannot be obtained."""


@dataclass(frozen=True)
class VerifiedIdentity:
    issuer: str
    subject: str


class Auth0TokenVerifier:
    """Verify an Auth0 access token against a single trusted issuer."""

    def __init__(self, *, issuer: str, audience: str, required_scope: str, key_client=None) -> None:
        parts = urlsplit(issuer)
        if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
                or parts.path != "/" or parts.query or parts.fragment or parts.port not in (None, 443)):
            raise ValueError("A trusted HTTPS issuer ending in / is required.")
        if not isinstance(audience, str) or not audience.strip() or audience != audience.strip():
            raise ValueError("A nonblank API audience is required.")
        if not isinstance(required_scope, str) or not required_scope or any(c.isspace() for c in required_scope):
            raise ValueError("One API scope is required.")
        self.issuer = issuer
        self.audience = audience
        self.required_scope = required_scope
        self.key_client = key_client or PyJWKClient(
            issuer + ".well-known/jwks.json", lifespan=300, timeout=5, cooldown_duration=30,
        )

    def verify(self, token: str) -> VerifiedIdentity:
        if not isinstance(token, str) or not token or len(token) > 8192:
            raise InvalidAccessToken("Invalid access token.")
        try:
            header = jwt.get_unverified_header(token)
            if (header.get("alg") != "RS256" or header.get("typ") not in ("JWT", "at+jwt")
                    or not isinstance(header.get("kid"), str) or not 1 <= len(header["kid"]) <= 255):
                raise InvalidAccessToken("Invalid access token.")
            key = self.key_client.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.audience, issuer=self.issuer,
                                options={"require": ["exp", "iat", "iss", "aud", "sub", "scope"]})
        except (PyJWKClientConnectionError, OSError):
            raise TokenKeysUnavailable("Sign-in is temporarily unavailable.") from None
        except (InvalidTokenError, PyJWKClientError, ValueError, TypeError):
            raise InvalidAccessToken("Invalid access token.") from None
        subject, scope = claims.get("sub"), claims.get("scope")
        if (not isinstance(subject, str) or not subject.strip() or len(subject) > 255
                or not isinstance(scope, str) or self.required_scope not in scope.split()):
            raise InvalidAccessToken("Invalid access token.")
        return VerifiedIdentity(issuer=self.issuer, subject=subject)

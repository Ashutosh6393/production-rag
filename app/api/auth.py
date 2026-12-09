import asyncio
import json
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
import jwt
from jwt import PyJWKClient
from jwt.exceptions import InvalidTokenError, PyJWKClientConnectionError, PyJWKClientError


class InvalidAccessToken(ValueError):
    """The supplied access token is not valid for this API."""


class TokenKeysUnavailable(RuntimeError):
    """The trusted signing keys cannot be obtained."""


class InvalidUserInfo(ValueError):
    """The identity service did not provide a matching verified email."""


class UserInfoUnavailable(RuntimeError):
    """The identity service cannot provide user information."""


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


async def get_verified_email(
    token: str, *, verifier: Auth0TokenVerifier, client: httpx.AsyncClient,
) -> tuple[VerifiedIdentity, str]:
    """Verify a token and retrieve its matching verified email from Auth0."""
    identity = await asyncio.to_thread(verifier.verify, token)
    if identity.issuer != verifier.issuer:
        raise InvalidUserInfo("Invalid user information.")
    body = bytearray()
    try:
        async with client.stream("GET", verifier.issuer + "userinfo", headers={"Authorization": f"Bearer {token}"},
                                 timeout=5, follow_redirects=False) as response:
            if response.status_code != 200:
                raise UserInfoUnavailable("Sign-in is temporarily unavailable.")
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 65536:
                    raise InvalidUserInfo("Invalid user information.")
    except httpx.HTTPError:
        raise UserInfoUnavailable("Sign-in is temporarily unavailable.") from None
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise InvalidUserInfo("Invalid user information.") from None
    if not isinstance(data, dict) or data.get("sub") != identity.subject or data.get("email_verified") is not True:
        raise InvalidUserInfo("Invalid user information.")
    email = data.get("email")
    if (not isinstance(email, str) or not email or len(email) > 320 or email != email.strip()
            or email.count("@") != 1 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in email)):
        raise InvalidUserInfo("Invalid user information.")
    local, domain = email.split("@")
    if not local or not domain:
        raise InvalidUserInfo("Invalid user information.")
    return identity, email

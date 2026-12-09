import asyncio
from unittest.mock import Mock

import httpx
import pytest

from app.api.auth import InvalidAccessToken, VerifiedIdentity


def test_verified_user_info_matches_the_access_token():
    from app.api.auth import get_verified_email

    async def check():
        verifier = Mock(issuer="https://example.us.auth0.com/")
        verifier.verify.return_value = VerifiedIdentity(issuer=verifier.issuer, subject="auth0|123")

        def response(request):
            assert str(request.url) == "https://example.us.auth0.com/userinfo"
            assert request.headers["authorization"] == "Bearer access-token"
            return httpx.Response(200, json={"sub": "auth0|123", "email": "user@example.com", "email_verified": True})

        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            identity, email = await get_verified_email("access-token", verifier=verifier, client=client)
        assert identity.subject == "auth0|123" and email == "user@example.com"

    asyncio.run(check())


@pytest.mark.parametrize("body", [
    {"sub": "other", "email": "user@example.com", "email_verified": True},
    {"sub": "auth0|123", "email": "user@example.com", "email_verified": False},
    {"sub": "auth0|123", "email_verified": True},
    {"sub": "auth0|123", "email": "user\0@example.com", "email_verified": True},
])
def test_unverified_or_mismatched_user_info_is_rejected(body):
    from app.api.auth import InvalidUserInfo, get_verified_email

    async def check():
        verifier = Mock(issuer="https://example.us.auth0.com/")
        verifier.verify.return_value = VerifiedIdentity(issuer=verifier.issuer, subject="auth0|123")
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))) as client:
            with pytest.raises(InvalidUserInfo):
                await get_verified_email("access-token", verifier=verifier, client=client)

    asyncio.run(check())


def test_provider_failures_and_oversized_responses_are_safe():
    from app.api.auth import InvalidUserInfo, UserInfoUnavailable, get_verified_email

    async def check():
        verifier = Mock(issuer="https://example.us.auth0.com/")
        verifier.verify.return_value = VerifiedIdentity(issuer=verifier.issuer, subject="auth0|123")
        for response, error in [(httpx.Response(302, headers={"location": "https://evil.example/"}), UserInfoUnavailable),
                                (httpx.Response(503, text="private details"), UserInfoUnavailable),
                                (httpx.Response(200, text="x" * 70000), InvalidUserInfo),
                                (httpx.Response(200, text="not json"), InvalidUserInfo)]:
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _, response=response: response),
                                         follow_redirects=True) as client:
                with pytest.raises(error) as caught:
                    await get_verified_email("access-token", verifier=verifier, client=client)
                assert "private details" not in str(caught.value)
        verifier.verify.side_effect = InvalidAccessToken("Invalid access token.")
        transport = httpx.MockTransport(lambda _: pytest.fail("Do not call user-info for an invalid token"))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(InvalidAccessToken):
                await get_verified_email("bad-token", verifier=verifier, client=client)

        verifier.verify.side_effect = None
        def timeout(_request):
            raise httpx.ReadTimeout("private provider details")
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
            with pytest.raises(UserInfoUnavailable) as caught:
                await get_verified_email("access-token", verifier=verifier, client=client)
            assert "private provider details" not in str(caught.value)

    asyncio.run(check())

import asyncio

from fastapi import HTTPException, Request

from app.api.auth import InvalidAccessToken, TokenKeysUnavailable, VerifiedIdentity


async def verified_request_identity(request: Request) -> VerifiedIdentity:
    """Verify a bearer token using the app's trusted Auth0 verifier."""
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Invalid access token.")
    verifier = getattr(request.app.state, "auth0_verifier", None)
    if verifier is None:
        raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable.")
    try:
        return await asyncio.to_thread(verifier.verify, parts[1])
    except InvalidAccessToken:
        raise HTTPException(status_code=401, detail="Invalid access token.") from None
    except TokenKeysUnavailable:
        raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable.") from None

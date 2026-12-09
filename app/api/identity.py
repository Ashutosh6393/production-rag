import asyncio
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.access import active_membership
from app.api.auth import InvalidAccessToken, TokenKeysUnavailable, VerifiedIdentity
from app.db.models import User


@dataclass(frozen=True)
class WorkspaceContext:
    tenant_id: UUID
    user_id: UUID


def bearer_token(request: Request) -> str:
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Invalid access token.")
    return parts[1]


async def verified_request_identity(request: Request) -> VerifiedIdentity:
    """Verify a bearer token using the app's trusted Auth0 verifier."""
    token = bearer_token(request)
    verifier = getattr(request.app.state, "auth0_verifier", None)
    if verifier is None:
        raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable.")
    try:
        return await asyncio.to_thread(verifier.verify, token)
    except InvalidAccessToken:
        raise HTTPException(status_code=401, detail="Invalid access token.") from None
    except TokenKeysUnavailable:
        raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable.") from None


async def verified_workspace(request: Request) -> WorkspaceContext:
    """Resolve the verified user and their active membership in the selected workspace."""
    identity = await verified_request_identity(request)
    try:
        tenant_id = UUID(request.headers.get("x-workspace-id", ""))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail="A valid workspace is required.") from None
    try:
        async with request.app.state.database.session_factory.begin() as session:
            user = await session.scalar(select(User).where(User.issuer == identity.issuer,
                User.subject == identity.subject, User.is_active.is_(True)))
            if user is None:
                raise HTTPException(status_code=401, detail="Invalid access token.")
            if await active_membership(session, tenant_id=tenant_id, user_id=user.id) is None:
                raise HTTPException(status_code=403, detail="Workspace access denied.")
            return WorkspaceContext(tenant_id=tenant_id, user_id=user.id)
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Workspace is temporarily unavailable.") from None

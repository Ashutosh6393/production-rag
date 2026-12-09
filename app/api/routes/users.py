from datetime import datetime
from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.auth import (
    InvalidAccessToken,
    InvalidUserInfo,
    TokenKeysUnavailable,
    UserInfoUnavailable,
    get_verified_email,
)
from app.api.identity import bearer_token, verified_request_identity, verified_workspace
from app.api.invitations import InvitationError, accept_invitation, create_invitation
from app.db.models import Tenant, User, WorkspaceMembership

router = APIRouter()


class WorkspaceSummary(BaseModel):
    workspace_id: UUID
    name: str
    role: str


class CurrentUserResponse(BaseModel):
    user_id: UUID
    display_name: str | None
    workspaces: list[WorkspaceSummary]


class InvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=320)
    role: Literal["ADMIN", "MEMBER"]


class InvitationCreated(BaseModel):
    invitation_id: UUID
    expires_at: datetime
    secret: str


class InvitationAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: SecretStr


class InvitationAccepted(BaseModel):
    workspace_id: UUID


@router.get("/me", response_model=CurrentUserResponse)
async def current_user(request: Request) -> CurrentUserResponse:
    identity = await verified_request_identity(request)
    try:
        async with request.app.state.database.session_factory.begin() as session:
            user = await session.scalar(select(User).where(
                User.issuer == identity.issuer, User.subject == identity.subject, User.is_active.is_(True)))
            if user is None:
                raise HTTPException(status_code=401, detail="Invalid access token.")
            rows = (await session.execute(
                select(WorkspaceMembership, Tenant)
                .join(Tenant, Tenant.id == WorkspaceMembership.tenant_id)
                .join(User, User.id == WorkspaceMembership.user_id)
                .where(WorkspaceMembership.user_id == user.id, WorkspaceMembership.is_active.is_(True),
                       Tenant.is_active.is_(True), User.is_active.is_(True))
                .order_by(Tenant.id)
            )).all()
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Account is temporarily unavailable.") from None
    return CurrentUserResponse(user_id=user.id, display_name=user.display_name,
        workspaces=[WorkspaceSummary(workspace_id=tenant.id, name=tenant.name, role=membership.role)
                    for membership, tenant in rows])


@router.post("/workspaces/{workspace_id}/invitations", response_model=InvitationCreated, status_code=201)
async def invite_user(workspace_id: UUID, body: InvitationCreate, request: Request, response: Response) -> InvitationCreated:
    context = await verified_workspace(request)
    if workspace_id != context.tenant_id:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    try:
        async with request.app.state.database.session_factory.begin() as session:
            invitation, secret = await create_invitation(session, tenant_id=context.tenant_id, actor_id=context.user_id,
                                                          email=body.email, role=body.role)
            response.headers["Cache-Control"] = "no-store"
            return InvitationCreated(invitation_id=invitation.id, expires_at=invitation.expires_at, secret=secret)
    except InvitationError:
        raise HTTPException(status_code=403, detail="Invitation cannot be created.") from None
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Invitation is temporarily unavailable.") from None


@router.post("/invitations/accept", response_model=InvitationAccepted)
async def accept_user_invitation(body: InvitationAccept, request: Request) -> InvitationAccepted:
    token = bearer_token(request)
    verifier = getattr(request.app.state, "auth0_verifier", None)
    if verifier is None:
        raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable.")
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            identity, email = await get_verified_email(token, verifier=verifier, client=client)
        async with request.app.state.database.session_factory.begin() as session:
            membership = await accept_invitation(session, secret=body.secret.get_secret_value(),
                                                  identity=identity, verified_email=email)
            return InvitationAccepted(workspace_id=membership.tenant_id)
    except InvalidAccessToken:
        raise HTTPException(status_code=401, detail="Invalid access token.") from None
    except (InvalidUserInfo, InvitationError):
        raise HTTPException(status_code=400, detail="Invalid invitation.") from None
    except (TokenKeysUnavailable, UserInfoUnavailable, SQLAlchemyError):
        raise HTTPException(status_code=503, detail="Invitation is temporarily unavailable.") from None

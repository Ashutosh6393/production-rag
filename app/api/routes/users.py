from datetime import datetime
from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, field_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.access import active_membership
from app.api.auth import (
    InvalidAccessToken,
    InvalidUserInfo,
    TokenKeysUnavailable,
    UserInfoUnavailable,
    get_verified_email,
)
from app.api.identity import bearer_token, verified_request_identity, verified_workspace
from app.api.invitations import InvitationError, accept_invitation, create_invitation, revoke_invitation
from app.api.memberships import MembershipError, change_membership
from app.api.sharing import SharingError, list_document_access, set_document_access
from app.db.models import DocumentPermission, Tenant, User, WorkspaceMembership

router = APIRouter()


class WorkspaceSummary(BaseModel):
    workspace_id: UUID
    name: str
    role: str


class CurrentUserResponse(BaseModel):
    user_id: UUID
    display_name: str | None
    workspaces: list[WorkspaceSummary]


class WorkspaceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)

    @field_validator("name", mode="before")
    @classmethod
    def trim_name(cls, value):
        return value.strip() if isinstance(value, str) else value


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


class MemberChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["ADMIN", "MEMBER"]
    is_active: StrictBool


class MemberSummary(BaseModel):
    user_id: UUID
    display_name: str | None
    email: str | None
    role: str


class MemberPage(BaseModel):
    members: list[MemberSummary]
    next_after: UUID | None


class AccessChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    permission: DocumentPermission


class AccessSummary(BaseModel):
    user_id: UUID
    display_name: str | None
    permission: DocumentPermission


class AccessPage(BaseModel):
    grants: list[AccessSummary]
    next_after: UUID | None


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


@router.patch("/workspaces/{workspace_id}")
async def rename_workspace(workspace_id: UUID, body: WorkspaceUpdate, request: Request) -> dict[str, str]:
    context = await verified_workspace(request)
    if workspace_id != context.tenant_id:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    try:
        async with request.app.state.database.session_factory.begin() as session:
            tenant = await session.scalar(select(Tenant).where(Tenant.id == workspace_id,
                                          Tenant.is_active.is_(True)).with_for_update())
            actor = await active_membership(session, tenant_id=workspace_id, user_id=context.user_id)
            if tenant is None or actor is None or actor.role != "ADMIN":
                raise HTTPException(status_code=403, detail="Workspace access denied.")
            tenant.name = body.name
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Workspace is temporarily unavailable.") from None
    return {"name": body.name}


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


@router.get("/workspaces/{workspace_id}/members", response_model=MemberPage)
async def list_members(workspace_id: UUID, request: Request, limit: int = Query(default=25, ge=1, le=100),
                       after: UUID | None = None) -> MemberPage:
    context = await verified_workspace(request)
    if workspace_id != context.tenant_id:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    try:
        async with request.app.state.database.session_factory.begin() as session:
            actor = await active_membership(session, tenant_id=workspace_id, user_id=context.user_id)
            if actor is None or actor.role != "ADMIN":
                raise HTTPException(status_code=403, detail="Workspace access denied.")
            statement = (select(WorkspaceMembership, User).join(User, User.id == WorkspaceMembership.user_id)
                         .where(WorkspaceMembership.tenant_id == workspace_id, WorkspaceMembership.is_active.is_(True),
                                User.is_active.is_(True)))
            if after is not None:
                statement = statement.where(User.id > after)
            rows = (await session.execute(statement.order_by(User.id).limit(limit + 1))).all()
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Members are temporarily unavailable.") from None
    page = rows[:limit]
    return MemberPage(members=[MemberSummary(user_id=user.id, display_name=user.display_name, email=user.email,
                                             role=membership.role) for membership, user in page],
                      next_after=page[-1][1].id if len(rows) > limit else None)


@router.patch("/workspaces/{workspace_id}/members/{user_id}", status_code=200)
async def update_member(workspace_id: UUID, user_id: UUID, body: MemberChange, request: Request) -> dict[str, str]:
    context = await verified_workspace(request)
    if workspace_id != context.tenant_id:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    try:
        async with request.app.state.database.session_factory.begin() as session:
            await change_membership(session, tenant_id=workspace_id, actor_id=context.user_id, target_id=user_id,
                                    role=body.role, is_active=body.is_active)
    except MembershipError:
        raise HTTPException(status_code=403, detail="Membership cannot be changed.") from None
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Membership is temporarily unavailable.") from None
    return {"status": "updated"}


@router.delete("/workspaces/{workspace_id}/invitations/{invitation_id}", status_code=204)
async def delete_invitation(workspace_id: UUID, invitation_id: UUID, request: Request) -> Response:
    context = await verified_workspace(request)
    if workspace_id != context.tenant_id:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    try:
        async with request.app.state.database.session_factory.begin() as session:
            await revoke_invitation(session, tenant_id=workspace_id, actor_id=context.user_id, invitation_id=invitation_id)
    except InvitationError:
        raise HTTPException(status_code=403, detail="Invitation cannot be revoked.") from None
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Invitation is temporarily unavailable.") from None
    return Response(status_code=204)


@router.get("/documents/{document_id}/access", response_model=AccessPage)
async def document_access(document_id: UUID, request: Request, limit: int = Query(default=25, ge=1, le=100),
                          after: UUID | None = None) -> AccessPage:
    context = await verified_workspace(request)
    try:
        async with request.app.state.database.session_factory.begin() as session:
            rows = await list_document_access(session, tenant_id=context.tenant_id, document_id=document_id,
                                              actor_id=context.user_id, limit=limit, after=after)
    except SharingError:
        raise HTTPException(status_code=404, detail="Document not found.") from None
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Document access is temporarily unavailable.") from None
    page = rows[:limit]
    return AccessPage(grants=[AccessSummary(user_id=user.id, display_name=user.display_name, permission=grant.permission)
                              for grant, user in page], next_after=page[-1][0].id if len(rows) > limit else None)


async def _change_document_access(document_id: UUID, user_id: UUID, request: Request,
                                  permission: DocumentPermission | None) -> Response:
    context = await verified_workspace(request)
    try:
        async with request.app.state.database.session_factory.begin() as session:
            await set_document_access(session, tenant_id=context.tenant_id, document_id=document_id,
                                      actor_id=context.user_id, target_id=user_id, permission=permission)
    except SharingError:
        raise HTTPException(status_code=404, detail="Document not found.") from None
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Document access is temporarily unavailable.") from None
    return Response(status_code=204)


@router.put("/documents/{document_id}/access/{user_id}", status_code=204)
async def grant_document_access(document_id: UUID, user_id: UUID, body: AccessChange, request: Request) -> Response:
    return await _change_document_access(document_id, user_id, request, body.permission)


@router.delete("/documents/{document_id}/access/{user_id}", status_code=204)
async def remove_document_access(document_id: UUID, user_id: UUID, request: Request) -> Response:
    return await _change_document_access(document_id, user_id, request, None)

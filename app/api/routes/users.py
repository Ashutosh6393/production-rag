from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.identity import verified_request_identity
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

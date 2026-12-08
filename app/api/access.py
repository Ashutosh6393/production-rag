from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    Tenant,
    User,
    WorkspaceMembership,
)


async def active_membership(session: AsyncSession, *, tenant_id: UUID, user_id: UUID) -> WorkspaceMembership | None:
    """Find a current membership only when its user and workspace are active."""
    return await session.scalar(
        select(WorkspaceMembership)
        .join(Tenant, Tenant.id == WorkspaceMembership.tenant_id)
        .join(User, User.id == WorkspaceMembership.user_id)
        .where(WorkspaceMembership.tenant_id == tenant_id, WorkspaceMembership.user_id == user_id,
               WorkspaceMembership.is_active.is_(True), Tenant.is_active.is_(True), User.is_active.is_(True))
    )


def readable_documents(*, tenant_id: UUID, user_id: UUID):
    """Select only non-archived documents readable by an active workspace member."""
    member = exists(
        select(WorkspaceMembership.id)
        .join(User, User.id == WorkspaceMembership.user_id)
        .where(WorkspaceMembership.tenant_id == Document.tenant_id, WorkspaceMembership.user_id == user_id,
               WorkspaceMembership.is_active.is_(True), User.is_active.is_(True))
    )
    grant = exists(select(DocumentACL.id).where(
        DocumentACL.tenant_id == Document.tenant_id, DocumentACL.document_id == Document.id,
        DocumentACL.principal_type == DocumentACLPrincipalType.USER, DocumentACL.principal_id == user_id,
        DocumentACL.permission.in_((DocumentPermission.READ, DocumentPermission.WRITE, DocumentPermission.ADMIN)),
    ))
    return (select(Document).join(Tenant, Tenant.id == Document.tenant_id)
            .where(Document.tenant_id == tenant_id, Document.archived_at.is_(None), Tenant.is_active.is_(True),
                   member, grant))

from uuid import UUID

from sqlalchemy import delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.access import active_membership
from app.db.models import (
    AccessAudit,
    Document,
    DocumentACL,
    DocumentACLPrincipalType,
    DocumentPermission,
    Tenant,
    User,
    WorkspaceMembership,
)


class MembershipError(ValueError):
    """A workspace membership change cannot be made."""


async def change_membership(
    session: AsyncSession, *, tenant_id: UUID, actor_id: UUID, target_id: UUID, role: str, is_active: bool,
) -> None:
    """Change one membership while preserving active workspace and document admins."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before changing a membership.")
    if role not in {"ADMIN", "MEMBER"} or not isinstance(is_active, bool):
        raise MembershipError("Membership cannot be changed.")
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id, Tenant.is_active.is_(True)).with_for_update())
    actor = await active_membership(session, tenant_id=tenant_id, user_id=actor_id)
    target = await session.scalar(select(WorkspaceMembership).where(
        WorkspaceMembership.tenant_id == tenant_id, WorkspaceMembership.user_id == target_id).with_for_update())
    target_user = await session.scalar(select(User).where(User.id == target_id))
    if (tenant is None or actor is None or actor.role != "ADMIN" or target is None or target_user is None
            or actor_id == target_id):
        raise MembershipError("Membership cannot be changed.")
    if is_active and not target_user.is_active:
        raise MembershipError("Membership cannot be changed.")
    if target.is_active and target.role == "ADMIN" and (not is_active or role != "ADMIN"):
        other_admin = await session.scalar(select(exists(
            select(WorkspaceMembership.id).join(User, User.id == WorkspaceMembership.user_id).where(
                WorkspaceMembership.tenant_id == tenant_id, WorkspaceMembership.user_id != target_id,
                WorkspaceMembership.role == "ADMIN", WorkspaceMembership.is_active.is_(True), User.is_active.is_(True)))))
        if not other_admin:
            raise MembershipError("Membership cannot be changed.")
    if target.is_active and not is_active:
        owned = select(DocumentACL.document_id).where(
            DocumentACL.tenant_id == tenant_id, DocumentACL.principal_type == DocumentACLPrincipalType.USER,
            DocumentACL.principal_id == target_id, DocumentACL.permission == DocumentPermission.ADMIN)
        documents = list(await session.scalars(select(Document).where(
            Document.tenant_id == tenant_id, Document.id.in_(owned)).order_by(Document.id).with_for_update()))
        for document in documents:
            other_admin = await session.scalar(select(exists(
                select(DocumentACL.id)
                .join(WorkspaceMembership, (WorkspaceMembership.tenant_id == DocumentACL.tenant_id)
                      & (WorkspaceMembership.user_id == DocumentACL.principal_id))
                .join(User, User.id == WorkspaceMembership.user_id)
                .where(DocumentACL.tenant_id == tenant_id, DocumentACL.document_id == document.id,
                       DocumentACL.principal_type == DocumentACLPrincipalType.USER,
                       DocumentACL.principal_id != target_id, DocumentACL.permission == DocumentPermission.ADMIN,
                       WorkspaceMembership.is_active.is_(True), User.is_active.is_(True)))))
            if not other_admin:
                raise MembershipError("Membership cannot be changed.")
        await session.execute(delete(DocumentACL).where(
            DocumentACL.tenant_id == tenant_id, DocumentACL.principal_type == DocumentACLPrincipalType.USER,
            DocumentACL.principal_id == target_id))
    target.role = role
    target.is_active = is_active
    target.updated_at = await session.scalar(select(func.clock_timestamp()))
    session.add(AccessAudit(tenant_id=tenant_id, actor_id=actor_id, action="membership.changed",
                            outcome="SUCCESS", target_id=target_id))
    await session.flush()

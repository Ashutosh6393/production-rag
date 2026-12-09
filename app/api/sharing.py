from uuid import UUID

from sqlalchemy import delete, exists, select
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


class SharingError(ValueError):
    """A document access change cannot be made."""


async def list_document_access(
    session: AsyncSession, *, tenant_id: UUID, document_id: UUID, actor_id: UUID, limit: int, after: UUID | None,
):
    """List explicit grants only for a current document administrator."""
    actor = await active_membership(session, tenant_id=tenant_id, user_id=actor_id)
    document = await session.scalar(select(Document).where(Document.id == document_id, Document.tenant_id == tenant_id,
        Document.archived_at.is_(None)))
    admin = await session.scalar(select(exists(select(DocumentACL.id).where(
        DocumentACL.tenant_id == tenant_id, DocumentACL.document_id == document_id,
        DocumentACL.principal_type == DocumentACLPrincipalType.USER, DocumentACL.principal_id == actor_id,
        DocumentACL.permission == DocumentPermission.ADMIN))))
    if actor is None or document is None or not admin:
        raise SharingError("Document access cannot be read.")
    statement = (select(DocumentACL, User)
        .join(User, User.id == DocumentACL.principal_id)
        .join(WorkspaceMembership, (WorkspaceMembership.tenant_id == DocumentACL.tenant_id)
              & (WorkspaceMembership.user_id == User.id))
        .where(DocumentACL.tenant_id == tenant_id, DocumentACL.document_id == document_id,
               DocumentACL.principal_type == DocumentACLPrincipalType.USER,
               User.is_active.is_(True), WorkspaceMembership.is_active.is_(True)))
    if after is not None:
        statement = statement.where(DocumentACL.id > after)
    return (await session.execute(statement.order_by(DocumentACL.id).limit(limit + 1))).all()


async def set_document_access(
    session: AsyncSession, *, tenant_id: UUID, document_id: UUID, actor_id: UUID, target_id: UUID,
    permission: DocumentPermission | None,
) -> None:
    """Replace or remove one user's grant inside the caller's transaction."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before changing document access.")
    if permission is not None and not isinstance(permission, DocumentPermission):
        raise SharingError("Document access cannot be changed.")
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id, Tenant.is_active.is_(True)).with_for_update())
    document = await session.scalar(select(Document).where(Document.id == document_id, Document.tenant_id == tenant_id,
        Document.archived_at.is_(None)).with_for_update())
    actor = await active_membership(session, tenant_id=tenant_id, user_id=actor_id)
    target = await active_membership(session, tenant_id=tenant_id, user_id=target_id)
    actor_admin = await session.scalar(select(exists(select(DocumentACL.id).where(
        DocumentACL.tenant_id == tenant_id, DocumentACL.document_id == document_id,
        DocumentACL.principal_type == DocumentACLPrincipalType.USER, DocumentACL.principal_id == actor_id,
        DocumentACL.permission == DocumentPermission.ADMIN))))
    if tenant is None or document is None or actor is None or not actor_admin or (permission is not None and target is None):
        raise SharingError("Document access cannot be changed.")
    target_grants = list(await session.scalars(select(DocumentACL).where(
        DocumentACL.tenant_id == tenant_id, DocumentACL.document_id == document_id,
        DocumentACL.principal_type == DocumentACLPrincipalType.USER, DocumentACL.principal_id == target_id)))
    if permission is None and not target_grants:
        raise SharingError("Document access cannot be changed.")
    if permission is not DocumentPermission.ADMIN and any(item.permission is DocumentPermission.ADMIN for item in target_grants):
        other_admin = await session.scalar(select(exists(
            select(DocumentACL.id)
            .join(WorkspaceMembership, (WorkspaceMembership.tenant_id == DocumentACL.tenant_id)
                  & (WorkspaceMembership.user_id == DocumentACL.principal_id))
            .join(User, User.id == WorkspaceMembership.user_id)
            .where(DocumentACL.tenant_id == tenant_id, DocumentACL.document_id == document_id,
                   DocumentACL.principal_type == DocumentACLPrincipalType.USER,
                   DocumentACL.principal_id != target_id, DocumentACL.permission == DocumentPermission.ADMIN,
                   WorkspaceMembership.is_active.is_(True), User.is_active.is_(True)))))
        if not other_admin:
            raise SharingError("Document access cannot be changed.")
    await session.execute(delete(DocumentACL).where(
        DocumentACL.tenant_id == tenant_id, DocumentACL.document_id == document_id,
        DocumentACL.principal_type == DocumentACLPrincipalType.USER, DocumentACL.principal_id == target_id))
    if permission is not None:
        session.add(DocumentACL(tenant_id=tenant_id, document_id=document_id,
                                principal_type=DocumentACLPrincipalType.USER, principal_id=target_id,
                                permission=permission))
    session.add(AccessAudit(tenant_id=tenant_id, actor_id=actor_id, action="document.access.changed",
                            outcome="SUCCESS", target_id=target_id))
    await session.flush()

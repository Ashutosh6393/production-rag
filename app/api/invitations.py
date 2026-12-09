import hashlib
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.access import active_membership
from app.api.auth import VerifiedIdentity
from app.db.models import AccessAudit, Tenant, User, WorkspaceInvitation, WorkspaceMembership


class InvitationError(ValueError):
    """An invitation request cannot be completed."""


def _email(value: str) -> str:
    if not isinstance(value, str) or value != value.strip() or len(value) > 320 or value.count("@") != 1:
        raise InvitationError("Invalid invitation.")
    local, domain = value.split("@")
    if not local or not domain or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise InvitationError("Invalid invitation.")
    return local + "@" + domain.lower()


async def create_invitation(
    session: AsyncSession, *, tenant_id: UUID, actor_id: UUID, email: str, role: str,
) -> tuple[WorkspaceInvitation, str]:
    """Create one invitation; the caller owns the transaction and delivery of the secret."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before creating an invitation.")
    email = _email(email)
    if role not in {"ADMIN", "MEMBER"}:
        raise InvitationError("Invalid invitation.")
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id, Tenant.is_active.is_(True)).with_for_update())
    member = await active_membership(session, tenant_id=tenant_id, user_id=actor_id)
    if tenant is None or member is None or member.role != "ADMIN":
        raise InvitationError("Invalid invitation.")
    now = await session.scalar(select(func.clock_timestamp()))
    existing = await session.scalar(select(WorkspaceInvitation).where(
        WorkspaceInvitation.tenant_id == tenant_id, WorkspaceInvitation.email == email,
        WorkspaceInvitation.accepted_at.is_(None), WorkspaceInvitation.revoked_at.is_(None),
    ).with_for_update())
    if existing is not None:
        if existing.expires_at > now:
            raise InvitationError("Invalid invitation.")
        existing.revoked_at = now
        await session.flush()
    secret = secrets.token_urlsafe(32)
    invitation = WorkspaceInvitation(tenant_id=tenant_id, email=email, role=role,
        secret_hash=hashlib.sha256(secret.encode("ascii")).hexdigest(), expires_at=now + timedelta(days=7),
        created_by=actor_id, created_at=now)
    session.add(invitation)
    await session.flush()
    session.add(AccessAudit(tenant_id=tenant_id, actor_id=actor_id, action="invitation.created",
                            outcome="SUCCESS", target_id=invitation.id))
    await session.flush()
    return invitation, secret


async def accept_invitation(
    session: AsyncSession, *, secret: str, identity: VerifiedIdentity, verified_email: str,
) -> WorkspaceMembership:
    """Accept an invitation using identity and email verified by the trusted provider."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before accepting an invitation.")
    if not isinstance(secret, str) or not 32 <= len(secret) <= 128 or not secret.isascii():
        raise InvitationError("Invalid invitation.")
    email = _email(verified_email)
    if not isinstance(identity, VerifiedIdentity) or not identity.issuer or not identity.subject:
        raise InvitationError("Invalid invitation.")
    secret_hash = hashlib.sha256(secret.encode("ascii")).hexdigest()
    tenant_id = await session.scalar(select(WorkspaceInvitation.tenant_id).where(
        WorkspaceInvitation.secret_hash == secret_hash))
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id,
                                                       Tenant.is_active.is_(True)).with_for_update())
    if tenant is None:
        raise InvitationError("Invalid invitation.")
    invitation = await session.scalar(select(WorkspaceInvitation).where(
        WorkspaceInvitation.secret_hash == secret_hash, WorkspaceInvitation.tenant_id == tenant.id,
    ).with_for_update())
    now = await session.scalar(select(func.clock_timestamp()))
    if (invitation is None or invitation.accepted_at is not None or invitation.revoked_at is not None
            or invitation.expires_at <= now or invitation.email != email):
        raise InvitationError("Invalid invitation.")
    await session.execute(insert(User).values(id=uuid4(), issuer=identity.issuer, subject=identity.subject, email=email)
        .on_conflict_do_nothing(index_elements=[User.issuer, User.subject]))
    user = await session.scalar(select(User).where(User.issuer == identity.issuer, User.subject == identity.subject)
                                .with_for_update())
    if user is None or not user.is_active:
        raise InvitationError("Invalid invitation.")
    membership = await session.scalar(select(WorkspaceMembership).where(
        WorkspaceMembership.tenant_id == tenant.id, WorkspaceMembership.user_id == user.id).with_for_update())
    if membership is None:
        membership = WorkspaceMembership(tenant_id=tenant.id, user_id=user.id, role=invitation.role, is_active=True)
        session.add(membership)
    else:
        if membership.is_active or invitation.created_at <= membership.updated_at:
            raise InvitationError("Invalid invitation.")
        membership.role = invitation.role
        membership.is_active = True
    invitation.accepted_at = now
    session.add(AccessAudit(tenant_id=tenant.id, actor_id=user.id, action="invitation.accepted",
                            outcome="SUCCESS", target_id=invitation.id))
    await session.flush()
    return membership


async def revoke_invitation(session: AsyncSession, *, tenant_id: UUID, actor_id: UUID, invitation_id: UUID) -> None:
    """Revoke an unused invitation as a current workspace administrator."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before revoking an invitation.")
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id, Tenant.is_active.is_(True)).with_for_update())
    member = await active_membership(session, tenant_id=tenant_id, user_id=actor_id)
    if tenant is None or member is None or member.role != "ADMIN":
        raise InvitationError("Invalid invitation.")
    invitation = await session.scalar(select(WorkspaceInvitation).where(
        WorkspaceInvitation.id == invitation_id, WorkspaceInvitation.tenant_id == tenant_id,
        WorkspaceInvitation.accepted_at.is_(None), WorkspaceInvitation.revoked_at.is_(None)).with_for_update())
    if invitation is None:
        raise InvitationError("Invalid invitation.")
    invitation.revoked_at = await session.scalar(select(func.clock_timestamp()))
    session.add(AccessAudit(tenant_id=tenant_id, actor_id=actor_id, action="invitation.revoked",
                            outcome="SUCCESS", target_id=invitation.id))
    await session.flush()

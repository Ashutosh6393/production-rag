import argparse
import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    AccessAudit,
    DocumentACL,
    DocumentACLPrincipalType,
    Tenant,
    User,
    WorkspaceMembership,
)
from app.db.session import Database


class BootstrapError(ValueError):
    """The workspace cannot be bootstrapped safely."""


@dataclass(frozen=True)
class BootstrapResult:
    workspace_id: UUID | None
    user_id: UUID | None
    grants_to_transfer: int


async def bootstrap_workspace(
    session: AsyncSession, *, issuer: str, configured_issuer: str, subject: str, workspace_slug: str,
    workspace_name: str, local_principal_id: UUID, apply: bool = False,
) -> BootstrapResult:
    """Preview or create the first administrator and transfer local grants."""
    if not session.in_transaction():
        raise ValueError("Open a transaction before bootstrapping.")
    if (not issuer or issuer != configured_issuer or not subject or subject != subject.strip() or len(subject) > 255
            or any(ord(c) < 32 or ord(c) == 127 for c in subject)
            or not workspace_slug or workspace_slug != workspace_slug.strip() or len(workspace_slug) > 100
            or not workspace_name or workspace_name != workspace_name.strip() or len(workspace_name) > 200
            or not isinstance(local_principal_id, UUID) or not isinstance(apply, bool)):
        raise BootstrapError("Bootstrap settings are invalid.")
    statement = select(Tenant).where(Tenant.slug == workspace_slug)
    tenant = await session.scalar(statement.with_for_update() if apply else statement)
    user = await session.scalar(select(User).where(User.issuer == issuer, User.subject == subject))
    old_user = await session.get(User, local_principal_id)
    if (tenant is not None and not tenant.is_active) or (user is not None and not user.is_active):
        raise BootstrapError("Workspace or user is inactive.")
    if old_user is not None and (old_user.issuer != issuer or old_user.subject != subject):
        raise BootstrapError("The local identity already belongs to another user.")
    membership = None
    if tenant is not None and user is not None:
        membership = await session.scalar(select(WorkspaceMembership).where(
            WorkspaceMembership.tenant_id == tenant.id, WorkspaceMembership.user_id == user.id))
        if membership is not None and (not membership.is_active or membership.role != "ADMIN"):
            raise BootstrapError("The existing membership conflicts with bootstrap.")
    if tenant is not None and membership is None:
        existing_admin = await session.scalar(select(WorkspaceMembership.id).where(
            WorkspaceMembership.tenant_id == tenant.id, WorkspaceMembership.is_active.is_(True),
            WorkspaceMembership.role == "ADMIN").limit(1))
        if existing_admin is not None:
            raise BootstrapError("The workspace already has an administrator.")
    grants = []
    if tenant is not None and (user is None or user.id != local_principal_id):
        grants = list(await session.scalars(select(DocumentACL).where(
            DocumentACL.tenant_id == tenant.id, DocumentACL.principal_type == DocumentACLPrincipalType.USER,
            DocumentACL.principal_id == local_principal_id)))
    if not apply:
        return BootstrapResult(workspace_id=tenant.id if tenant else None, user_id=user.id if user else None,
                               grants_to_transfer=len(grants))
    changed = bool(grants) or tenant is None or user is None or membership is None
    if tenant is None:
        tenant = Tenant(name=workspace_name, slug=workspace_slug)
        session.add(tenant)
        await session.flush()
    if user is None:
        user = User(issuer=issuer, subject=subject)
        session.add(user)
        await session.flush()
    if membership is None:
        session.add(WorkspaceMembership(tenant_id=tenant.id, user_id=user.id, role="ADMIN", is_active=True))
        await session.flush()
    for grant in grants:
        await session.execute(insert(DocumentACL).values(
            id=uuid4(), tenant_id=tenant.id, document_id=grant.document_id,
            principal_type=DocumentACLPrincipalType.USER, principal_id=user.id, permission=grant.permission,
        ).on_conflict_do_nothing(constraint="uq_document_acls_subject_permission"))
    if grants:
        await session.execute(delete(DocumentACL).where(
            DocumentACL.tenant_id == tenant.id, DocumentACL.principal_type == DocumentACLPrincipalType.USER,
            DocumentACL.principal_id == local_principal_id))
    if changed:
        session.add(AccessAudit(tenant_id=tenant.id, actor_id=user.id, action="workspace.bootstrapped",
                                outcome="SUCCESS", target_id=user.id))
    await session.flush()
    return BootstrapResult(workspace_id=tenant.id, user_id=user.id, grants_to_transfer=len(grants))


async def _run(args) -> None:
    settings = get_settings()
    if settings.auth_mode != "local" or settings.app_environment != "development" or not settings.auth0_domain:
        raise BootstrapError("Bootstrap requires local development mode and an Auth0 domain.")
    database = Database(settings)
    try:
        async with database.session_factory.begin() as session:
            result = await bootstrap_workspace(session, issuer=args.issuer,
                configured_issuer=f"https://{settings.auth0_domain}/", subject=args.subject,
                workspace_slug=args.workspace_slug, workspace_name=args.workspace_name,
                local_principal_id=settings.local_principal_id, apply=args.apply)
        print(f"{'Applied' if args.apply else 'Preview'}: {result.grants_to_transfer} local document grants.")
    finally:
        await database.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Preview or set up the first workspace administrator.")
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--workspace-slug", default="local")
    parser.add_argument("--workspace-name", default="Local")
    parser.add_argument("--apply", action="store_true", help="Apply changes after reviewing a preview.")
    asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    main()

import asyncio
import hashlib
import os
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.auth import VerifiedIdentity
from app.db.models import AccessAudit, Tenant, User, WorkspaceInvitation, WorkspaceMembership


def test_invitation_uses_verified_identity_and_one_time_secret():
    from app.api.invitations import InvitationError, accept_invitation, create_invitation

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Invitation test", slug=uuid4().hex)
                admin = User(issuer="https://issuer/", subject=uuid4().hex)
                member = User(issuer="https://issuer/", subject=uuid4().hex)
                session.add_all([tenant, admin, member])
                await session.flush()
                session.add_all([WorkspaceMembership(tenant_id=tenant.id, user_id=admin.id, role="ADMIN"),
                                 WorkspaceMembership(tenant_id=tenant.id, user_id=member.id, role="MEMBER")])
                await session.flush()
                with pytest.raises(InvitationError):
                    await create_invitation(session, tenant_id=tenant.id, actor_id=member.id,
                                            email="user@example.com", role="MEMBER")
                with pytest.raises(InvitationError):
                    await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                            email="user\0@example.com", role="MEMBER")
                invite, secret = await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                                         email="user@EXAMPLE.COM", role="MEMBER")
                assert invite.email == "user@example.com"
                assert invite.secret_hash == hashlib.sha256(secret.encode()).hexdigest()
                assert secret != invite.secret_hash
                with pytest.raises(InvitationError):
                    await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                            email="user@example.com", role="MEMBER")
                identity = VerifiedIdentity(issuer="https://issuer/", subject=uuid4().hex)
                with pytest.raises(InvitationError):
                    await accept_invitation(session, secret=secret, identity=identity, verified_email="other@example.com")
                membership = await accept_invitation(session, secret=secret, identity=identity,
                                                      verified_email="user@example.com")
                assert membership.tenant_id == tenant.id and membership.role == "MEMBER"
                created = await session.get(User, membership.user_id)
                assert created.issuer == identity.issuer and created.subject == identity.subject
                with pytest.raises(InvitationError):
                    await accept_invitation(session, secret=secret, identity=identity, verified_email="user@example.com")
                assert await session.scalar(select(func.count()).select_from(AccessAudit).where(
                    AccessAudit.tenant_id == tenant.id)) == 2

                expired, old_secret = await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                                               email="expired@example.com", role="MEMBER")
                expired.expires_at = await session.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
                await session.flush()
                with pytest.raises(InvitationError):
                    await accept_invitation(session, secret=old_secret, identity=identity,
                                            verified_email="expired@example.com")
                replacement, _ = await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                                           email="expired@example.com", role="MEMBER")
                assert replacement.id != expired.id and expired.revoked_at is not None
                assert await session.scalar(select(func.count()).select_from(WorkspaceInvitation).where(
                    WorkspaceInvitation.tenant_id == tenant.id)) == 3
                _, admin_secret = await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                                           email="admin@example.com", role="MEMBER")
                with pytest.raises(InvitationError):
                    await accept_invitation(session, secret=admin_secret,
                        identity=VerifiedIdentity(issuer=admin.issuer, subject=admin.subject),
                        verified_email="admin@example.com")
                admin_membership = await session.scalar(select(WorkspaceMembership).where(
                    WorkspaceMembership.tenant_id == tenant.id, WorkspaceMembership.user_id == admin.id))
                assert admin_membership.role == "ADMIN" and admin_membership.is_active
                member.is_active = False
                await session.flush()
                _, disabled_secret = await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                                              email="disabled@example.com", role="MEMBER")
                with pytest.raises(InvitationError):
                    await accept_invitation(session, secret=disabled_secret,
                        identity=VerifiedIdentity(issuer=member.issuer, subject=member.subject),
                        verified_email="disabled@example.com")
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_concurrent_acceptance_succeeds_once():
    from app.api.invitations import InvitationError, accept_invitation, create_invitation

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        tenant_id = None
        admin_id = None
        identity = VerifiedIdentity(issuer="https://issuer/", subject=uuid4().hex)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Invitation race", slug=uuid4().hex)
                admin = User(issuer="https://issuer/", subject=uuid4().hex)
                session.add_all([tenant, admin])
                await session.flush()
                tenant_id, admin_id = tenant.id, admin.id
                session.add(WorkspaceMembership(tenant_id=tenant_id, user_id=admin_id, role="ADMIN"))
                await session.flush()
                _, secret = await create_invitation(session, tenant_id=tenant_id, actor_id=admin_id,
                                                     email="race@example.com", role="MEMBER")

            async def accept():
                try:
                    async with factory.begin() as session:
                        await accept_invitation(session, secret=secret, identity=identity, verified_email="race@example.com")
                    return True
                except InvitationError:
                    return False

            assert sorted(await asyncio.gather(accept(), accept())) == [False, True]
        finally:
            if tenant_id is not None:
                async with factory.begin() as session:
                    await session.execute(delete(AccessAudit).where(AccessAudit.tenant_id == tenant_id))
                    await session.execute(delete(WorkspaceInvitation).where(WorkspaceInvitation.tenant_id == tenant_id))
                    await session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.tenant_id == tenant_id))
                    await session.execute(delete(User).where((User.id == admin_id) | (User.subject == identity.subject)))
                    await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
            await engine.dispose()

    asyncio.run(check())


def test_removed_member_needs_a_new_invitation():
    from app.api.invitations import InvitationError, accept_invitation, create_invitation, revoke_invitation
    from app.api.memberships import change_membership

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable migrated PostgreSQL database.")

    async def check():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory.begin() as session:
                tenant = Tenant(name="Team", slug=uuid4().hex)
                admin = User(issuer="https://test/", subject=uuid4().hex)
                member = User(issuer="https://test/", subject=uuid4().hex)
                session.add_all([tenant, admin, member])
                await session.flush()
                session.add_all([WorkspaceMembership(tenant_id=tenant.id, user_id=admin.id, role="ADMIN"),
                                 WorkspaceMembership(tenant_id=tenant.id, user_id=member.id, role="MEMBER")])
                await session.flush()
                old, old_secret = await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                                           email="member@example.com", role="MEMBER")
                await change_membership(session, tenant_id=tenant.id, actor_id=admin.id, target_id=member.id,
                                        role="MEMBER", is_active=False)
                await change_membership(session, tenant_id=tenant.id, actor_id=admin.id, target_id=member.id,
                                        role="ADMIN", is_active=False)
                identity = VerifiedIdentity(issuer=member.issuer, subject=member.subject)
                with pytest.raises(InvitationError):
                    await accept_invitation(session, secret=old_secret, identity=identity,
                                            verified_email="member@example.com")
                await revoke_invitation(session, tenant_id=tenant.id, actor_id=admin.id, invitation_id=old.id)
                _, new_secret = await create_invitation(session, tenant_id=tenant.id, actor_id=admin.id,
                                                         email="member@example.com", role="MEMBER")
                restored = await accept_invitation(session, secret=new_secret, identity=identity,
                                                    verified_email="member@example.com")
                assert restored.is_active
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(check())

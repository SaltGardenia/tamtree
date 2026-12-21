"""Who gets an account when someone signs in through an identity provider.

A provider sign-in never opens sign-up: the instance stays invite-only after
its first account, and the first account is still made with a password.
The rules, in order:

1. A known `(issuer, subject)` signs in as the account it is linked to.
2. Otherwise a **verified** email that matches an existing account links to it,
   but only for a provider whose email claim can be trusted for that
   (`ExternalIdentity.trust_email`). Microsoft's cannot: its `email` claim is
   whatever the tenant admin typed, not a verified address (the "nOAuth"
   class), so a match there is refused with `link_required` and the person
   links Microsoft from their profile after signing in another way.
3. Otherwise the invite the sign-in carried is redeemed for that verified
   email, creating the account in the inviting workspace.
4. Otherwise a `TAMTREE_AUTH_DOMAIN_MAP` entry for the email's domain creates
   the account in that workspace with that role.
5. Otherwise the sign-in is refused with `no_account`.

`resolve_account` runs these inside the caller's transaction and is callable
on its own, so an extension that configures identity providers differently
(per organization, say) applies the same rules.
"""

import logging
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.identities import IdentityTaken, find_identity, link_identity
from tamtree_server.auth.session import _redeem_and_join
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.api_errors import ApiError

__all__ = [
    "AccountRefused",
    "DomainGrant",
    "ExternalIdentity",
    "ResolvedAccount",
    "parse_domain_map",
    "resolve_account",
]

logger = logging.getLogger("tamtree.login_accounts")

_ROLES = frozenset({"viewer", "editor", "admin", "owner"})


@dataclass(frozen=True)
class ExternalIdentity:
    """What an identity provider asserted about the person signing in."""

    #: The provider's id on this install (`google`, `github`, `oidc`, …).
    provider: str
    issuer: str
    #: The provider's stable id for the person. Never an email or a login name.
    subject: str
    email: str | None
    email_verified: bool
    name: str | None = None
    #: Whether a verified email from this provider may link to an existing
    #: account with that email (rule 2).
    trust_email: bool = True


@dataclass(frozen=True)
class DomainGrant:
    workspace_id: str
    role: str


@dataclass(frozen=True)
class ResolvedAccount:
    user_id: str
    #: `identity`, `email_link`, `invite` or `domain`: which rule admitted it.
    how: str
    #: True when rule 3 consumed the invite; the session must not redeem it again.
    invite_consumed: bool = False


class AccountRefused(Exception):
    """The sign-in admits no account. `code` is shown to the login page."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse_domain_map(raw: str) -> dict[str, DomainGrant]:
    """`example.com=<workspace id>:editor,…` → `{domain: grant}`. A malformed
    entry is logged and skipped, never half-applied."""
    grants: dict[str, DomainGrant] = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        domain, _, target = entry.partition("=")
        workspace_id, _, role = target.partition(":")
        domain, workspace_id, role = domain.strip().lower(), workspace_id.strip(), role.strip()
        if not domain or not workspace_id or role not in _ROLES - {"owner"}:
            logger.warning("TAMTREE_AUTH_DOMAIN_MAP: skipping malformed entry %r", entry)
            continue
        grants[domain] = DomainGrant(workspace_id=workspace_id, role=role)
    return grants


async def _user_by_email(conn: AsyncConnection, email: str) -> str | None:
    row = (
        await conn.execute(text("SELECT id FROM users WHERE email = :email"), {"email": email})
    ).first()
    return str(row.id) if row is not None else None


async def _create_user(conn: AsyncConnection, identity: ExternalIdentity) -> str:
    """An account with no password: it signs in through its identity."""
    assert identity.email is not None
    name = (identity.name or "").strip() or identity.email.split("@", 1)[0]
    row = (
        await conn.execute(
            text(
                "INSERT INTO users (email, password_hash, display_name)"
                " VALUES (:email, NULL, :name) RETURNING id"
            ),
            {"email": identity.email, "name": name},
        )
    ).one()
    return str(row.id)


async def _link(conn: AsyncConnection, user_id: str, identity: ExternalIdentity) -> None:
    try:
        await link_identity(
            conn,
            user_id=user_id,
            provider=identity.provider,
            issuer=identity.issuer,
            subject=identity.subject,
            email=identity.email,
        )
    except IdentityTaken as error:
        raise AccountRefused(
            "identity_taken", "This account is already linked to another Tamtree account."
        ) from error


async def resolve_account(
    conn: AsyncConnection,
    identity: ExternalIdentity,
    *,
    invite_token: str | None,
    domain_map: dict[str, DomainGrant],
) -> ResolvedAccount:
    """Apply the rules in the module docstring inside the caller's
    transaction. Raises `AccountRefused` when no rule admits the sign-in; the
    caller rolls back."""
    # 1. A known identity.
    user_id = await find_identity(conn, identity.issuer, identity.subject)
    if user_id is not None:
        return ResolvedAccount(user_id=user_id, how="identity")

    email = identity.email if identity.email and identity.email_verified else None
    existing = await _user_by_email(conn, identity.email) if identity.email else None

    # 2. An existing account with this email.
    if existing is not None:
        if email is None or not identity.trust_email:
            raise AccountRefused(
                "link_required",
                "An account with this email already exists. Sign in another way, then link"
                " this provider from your profile.",
            )
        await _link(conn, existing, identity)
        return ResolvedAccount(user_id=existing, how="email_link")

    if email is None:
        raise AccountRefused(
            "unverified_email",
            "Your provider did not confirm your email address, so it cannot be used to sign in.",
        )

    # 3. The invite the sign-in carried.
    if invite_token:
        user_id = await _create_user(conn, identity)
        try:
            invite = await _redeem_and_join(conn, invite_token, user_id, email)
        except ApiError as error:
            raise AccountRefused(
                "invite_invalid",
                "That invite link is invalid, expired, already used, or for another email.",
            ) from error
        await _land(conn, user_id, invite.workspace_id)
        await _link(conn, user_id, identity)
        return ResolvedAccount(user_id=user_id, how="invite", invite_consumed=True)

    # 4. The operator's domain map.
    grant = domain_map.get(email.rsplit("@", 1)[-1].lower())
    if grant is not None:
        user_id = await _create_user(conn, identity)
        await set_tenant(conn, grant.workspace_id)
        try:
            async with conn.begin_nested():
                await conn.execute(
                    text(
                        "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                        " VALUES (:ws, :user, :role)"
                    ),
                    {"ws": grant.workspace_id, "user": user_id, "role": grant.role},
                )
        except IntegrityError as error:
            logger.warning(
                "TAMTREE_AUTH_DOMAIN_MAP names workspace %s, which does not exist",
                grant.workspace_id,
            )
            raise AccountRefused("no_account", _NO_ACCOUNT) from error
        await record_audit(
            conn,
            WorkspaceContext(
                workspace_id=grant.workspace_id,
                principal=f"user:{user_id}",
                role=grant.role,
                scopes=[],
            ),
            action="member.join_by_domain",
            target_type="workspace_member",
            target_id=user_id,
            metadata={"email": email, "role": grant.role, "provider": identity.provider},
        )
        await _land(conn, user_id, grant.workspace_id)
        await _link(conn, user_id, identity)
        return ResolvedAccount(user_id=user_id, how="domain")

    # 5. Refuse: no open sign-up through a provider.
    raise AccountRefused("no_account", _NO_ACCOUNT)


_NO_ACCOUNT = "No account for this email. Ask a workspace owner for an invitation."


async def _land(conn: AsyncConnection, user_id: str, workspace_id: str) -> None:
    """A new account lands in the workspace it just joined."""
    await conn.execute(
        text("UPDATE users SET last_workspace_id = :ws WHERE id = :id"),
        {"ws": workspace_id, "id": user_id},
    )

"""Linked identities: an account's sign-ins through an identity provider.

One row per `(issuer, subject)`: the provider's stable id for the person, never
their email or login name, which can change. A row belongs to exactly one
account (the unique key), so one provider account cannot sign in as two
Tamtree accounts. Account-wide like `users` (migration 1796000000).

The signed-in user lists and unlinks their own here; linking happens at the
end of a provider sign-in (`login_providers.py`). Unlinking the last way to
sign in is refused: an account with no password keeps its only identity.
"""

import logging
from datetime import datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, _auth_deps
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.api_errors import ApiError

__all__ = [
    "IdentityTaken",
    "find_identity",
    "identities_router",
    "link_identity",
    "touch_identity",
]

logger = logging.getLogger("tamtree.identities")


class IdentityTaken(Exception):
    """The provider account is already linked to another Tamtree account."""


async def find_identity(conn: AsyncConnection, issuer: str, subject: str) -> str | None:
    """The account a provider identity signs in as, or None."""
    row = (
        await conn.execute(
            text("SELECT user_id FROM user_identities WHERE issuer = :iss AND subject = :sub"),
            {"iss": issuer, "sub": subject},
        )
    ).first()
    return str(row.user_id) if row is not None else None


async def link_identity(
    conn: AsyncConnection,
    *,
    user_id: str,
    provider: str,
    issuer: str,
    subject: str,
    email: str | None,
) -> bool:
    """Attach a provider identity to an account. True when a row was added,
    False when it was already this account's. Raises `IdentityTaken` when it
    belongs to another account."""
    row = (
        await conn.execute(
            text(
                "INSERT INTO user_identities (user_id, provider, issuer, subject, email_at_link)"
                " VALUES (:user, :provider, :iss, :sub, :email)"
                " ON CONFLICT (issuer, subject) DO NOTHING RETURNING id"
            ),
            {"user": user_id, "provider": provider, "iss": issuer, "sub": subject, "email": email},
        )
    ).first()
    if row is not None:
        return True
    owner = await find_identity(conn, issuer, subject)
    if owner != user_id:
        raise IdentityTaken(issuer)
    return False


async def touch_identity(conn: AsyncConnection, issuer: str, subject: str) -> None:
    await conn.execute(
        text(
            "UPDATE user_identities SET last_login_at = now()"
            " WHERE issuer = :iss AND subject = :sub"
        ),
        {"iss": issuer, "sub": subject},
    )


# -- routes -------------------------------------------------------------------

identities_router = APIRouter(prefix="/api/auth/identities")


class LinkedIdentityOut(BaseModel):
    id: str
    #: The provider id from `/api/auth/providers` (`google`, `github`, …).
    provider: str
    issuer: str
    email_at_link: str | None
    linked_at: datetime
    last_login_at: datetime | None


class LinkedIdentityList(BaseModel):
    items: list[LinkedIdentityOut]
    #: Whether the account has a password, so the screen can say why the last
    #: identity cannot be unlinked.
    has_password: bool


@identities_router.get("")
async def list_identities(request: Request, ctx: WorkspaceDep) -> LinkedIdentityList:
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    async with deps.db.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, provider, issuer, email_at_link, linked_at, last_login_at"
                    " FROM user_identities WHERE user_id = :id ORDER BY linked_at, id"
                ),
                {"id": user_id},
            )
        ).all()
        password_hash = (
            await conn.execute(
                text("SELECT password_hash FROM users WHERE id = :id"), {"id": user_id}
            )
        ).scalar_one()
    return LinkedIdentityList(
        items=[
            LinkedIdentityOut(
                id=str(row.id),
                provider=str(row.provider),
                issuer=str(row.issuer),
                email_at_link=str(row.email_at_link) if row.email_at_link else None,
                linked_at=row.linked_at,
                last_login_at=row.last_login_at,
            )
            for row in rows
        ],
        has_password=bool(password_hash),
    )


@identities_router.delete("/{identity_id}", status_code=204)
async def unlink_identity(identity_id: str, request: Request, ctx: WorkspaceDep) -> Response:
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    async with deps.db.begin() as conn:
        # Lock the account's identities so two unlinks cannot both pass the
        # last-method check.
        rows = (
            await conn.execute(
                text(
                    "SELECT id, provider FROM user_identities WHERE user_id = :user"
                    " ORDER BY id FOR UPDATE"
                ),
                {"user": user_id},
            )
        ).all()
        target = next((row for row in rows if str(row.id) == identity_id), None)
        if target is None:
            raise ApiError(404, "not_found", "No such linked account")
        password_hash = (
            await conn.execute(
                text("SELECT password_hash FROM users WHERE id = :id"), {"id": user_id}
            )
        ).scalar_one()
        if not password_hash and len(rows) == 1:
            raise ApiError(
                409,
                "conflict",
                "This is the only way to sign in to this account. Link another one first.",
            )
        await conn.execute(text("DELETE FROM user_identities WHERE id = :id"), {"id": identity_id})
        await set_tenant(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="auth.identity_unlink",
            target_type="user",
            target_id=user_id,
            metadata={"provider": str(target.provider)},
        )
    return Response(status_code=204)

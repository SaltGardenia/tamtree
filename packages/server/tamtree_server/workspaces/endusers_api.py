"""End-user identity (`/api/end-users`) — per-end-user memory.

An `end_users` row is a stable identity for widget/API/channel visitors; the
channels they appear on live in `end_user_identities`. Identity resolution is
get-or-create keyed by (channel, external_id) — a widget visitor id, a Slack
user id, an email — so later work (widgets, channel adapters post-v1) maps a
raw channel id to a durable identity through `resolve_end_user`.

The merge endpoint folds two identities into one: it re-points every FK that
references the source (`conversations`, `runs`, `end_user_identities`,
scope=user `agent_memories`) onto the target and deletes the source, so a person first
seen as an anonymous widget visitor and later as a signed-in email becomes one
memory subject.
"""

import json
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.keyset import PageLimit, keyset
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["endusers_router", "resolve_end_user"]

endusers_router = APIRouter(prefix="/api/end-users", dependencies=[Depends(require_workspace)])


class IdentityOut(BaseModel):
    channel: str
    external_id: str


class EndUserOut(BaseModel):
    id: str
    display_name: str
    identities: list[IdentityOut]
    conversation_count: int
    created_at: datetime
    updated_at: datetime


class EndUserPage(BaseModel):
    items: list[EndUserOut]
    #: Set when `limit` cut the page short; pass it back as `cursor`.
    next_cursor: str | None = None


class EndUserResolve(BaseModel):
    channel: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=256)
    display_name: str = ""


class EndUserMerge(BaseModel):
    source_id: str = Field(min_length=1)


_END_USER_SELECT = (
    "SELECT u.id, u.display_name, u.created_at, u.updated_at,"
    " (SELECT count(*) FROM conversations c WHERE c.end_user_id = u.id) AS conversation_count,"
    " COALESCE((SELECT json_agg(json_build_object("
    "   'channel', i.channel, 'external_id', i.external_id) ORDER BY i.channel, i.external_id)"
    "   FROM end_user_identities i WHERE i.end_user_id = u.id), '[]') AS identities"
    " FROM end_users u"
)


def _end_user_out(row: object) -> EndUserOut:
    r = row
    raw = r.identities  # type: ignore[attr-defined]
    identities = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    return EndUserOut(
        id=str(r.id),  # type: ignore[attr-defined]
        display_name=str(r.display_name or ""),  # type: ignore[attr-defined]
        identities=[IdentityOut(**i) for i in identities],
        conversation_count=int(r.conversation_count),  # type: ignore[attr-defined]
        created_at=r.created_at,  # type: ignore[attr-defined]
        updated_at=r.updated_at,  # type: ignore[attr-defined]
    )


async def _load(conn: AsyncConnection, end_user_id: str) -> EndUserOut:
    row = (
        await conn.execute(text(f"{_END_USER_SELECT} WHERE u.id = :id"), {"id": end_user_id})
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"end user {end_user_id} not found")
    return _end_user_out(row)


async def resolve_end_user(
    conn: AsyncConnection,
    workspace_id: str,
    *,
    channel: str,
    external_id: str,
    display_name: str = "",
) -> str:
    """Get-or-create the `end_users.id` for a (channel, external_id) identity.

    The caller must already have set `app.workspace_id` on `conn`. The UNIQUE
    (workspace_id, channel, external_id) constraint serializes concurrent
    creates: a racing insert raises `IntegrityError`, and we re-select the row
    the winner wrote. The inserts run in a savepoint so that the failed one
    rolls back alone. Without it the re-select would run in an aborted
    transaction and fail, which made the race a 500 instead of an adoption.
    """
    select_identity = text(
        "SELECT end_user_id FROM end_user_identities"
        " WHERE channel = :channel AND external_id = :external_id"
    )
    params = {"channel": channel, "external_id": external_id}
    existing = (await conn.execute(select_identity, params)).first()
    if existing is not None:
        return str(existing.end_user_id)

    end_user_id = str(uuid7())
    try:
        async with conn.begin_nested():
            await _insert_identity(
                conn,
                workspace_id,
                end_user_id,
                channel=channel,
                external_id=external_id,
                display_name=display_name,
            )
    except IntegrityError:
        # A concurrent resolver won the UNIQUE race — adopt its identity.
        winner = (await conn.execute(select_identity, params)).first()
        if winner is None:  # pragma: no cover — the conflict implies a row exists
            raise
        return str(winner.end_user_id)
    return end_user_id


async def _insert_identity(
    conn: AsyncConnection,
    workspace_id: str,
    end_user_id: str,
    *,
    channel: str,
    external_id: str,
    display_name: str,
) -> None:
    await conn.execute(
        text(
            "INSERT INTO end_users (id, workspace_id, display_name)"
            " VALUES (:id, :workspace_id, :display_name)"
        ),
        {"id": end_user_id, "workspace_id": workspace_id, "display_name": display_name},
    )
    await conn.execute(
        text(
            "INSERT INTO end_user_identities"
            " (id, workspace_id, end_user_id, channel, external_id)"
            " VALUES (:id, :workspace_id, :end_user_id, :channel, :external_id)"
        ),
        {
            "id": str(uuid7()),
            "workspace_id": workspace_id,
            "end_user_id": end_user_id,
            "channel": channel,
            "external_id": external_id,
        },
    )


@endusers_router.get("")
async def list_end_users(
    ctx: WorkspaceDep, deps: DepsDep, limit: PageLimit = None, cursor: str | None = None
) -> EndUserPage:
    """Newest first.: `limit` pages it (keyset on created_at, id)."""
    ks = keyset(cursor, limit, key="u.created_at", row_id="u.id", descending=True)
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(f"{_END_USER_SELECT} WHERE TRUE{ks.where}{ks.order}"), ks.params
            )
        ).all()
    rows, next_cursor = ks.page(rows, "created_at")
    return EndUserPage(items=[_end_user_out(row) for row in rows], next_cursor=next_cursor)


@endusers_router.post("", status_code=201)
async def resolve_end_user_endpoint(
    body: EndUserResolve, ctx: WorkspaceDep, deps: DepsDep
) -> EndUserOut:
    """Get-or-create an identity. Idempotent: the same (channel, external_id)
    always resolves to the same `end_users` row."""
    async with _tx(deps, ctx.workspace_id) as conn:
        end_user_id = await resolve_end_user(
            conn,
            ctx.workspace_id,
            channel=body.channel,
            external_id=body.external_id,
            display_name=body.display_name,
        )
        return await _load(conn, end_user_id)


@endusers_router.get("/{end_user_id}")
async def get_end_user(end_user_id: str, ctx: WorkspaceDep, deps: DepsDep) -> EndUserOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _load(conn, end_user_id)


@endusers_router.post("/{end_user_id}/merge")
async def merge_end_users(
    end_user_id: str, body: EndUserMerge, ctx: WorkspaceDep, deps: DepsDep
) -> EndUserOut:
    """Fold `source_id` into `end_user_id` (the survivor). Re-points every FK
    onto the target and deletes the source; RLS scopes both to the caller's
    workspace, so a cross-workspace `source_id` is a 404."""
    if body.source_id == end_user_id:
        raise ApiError(422, "validation_error", "cannot merge an end user into itself")
    async with _tx(deps, ctx.workspace_id) as conn:
        await _load(conn, end_user_id)  # 404 if the survivor is missing
        await _load(conn, body.source_id)  # 404 if the source is missing / other workspace
        args = {"target": end_user_id, "source": body.source_id}
        await conn.execute(
            text("UPDATE conversations SET end_user_id = :target WHERE end_user_id = :source"),
            args,
        )
        # An API-triggered run carries its own end user. Left
        # behind, the source's DELETE below would null it (ON DELETE SET NULL).
        await conn.execute(
            text("UPDATE runs SET end_user_id = :target WHERE end_user_id = :source"), args
        )
        await conn.execute(
            text(
                "UPDATE end_user_identities SET end_user_id = :target WHERE end_user_id = :source"
            ),
            args,
        )
        await conn.execute(
            text(
                "UPDATE agent_memories SET scope_key = :target, updated_at = now()"
                " WHERE scope = 'user' AND scope_key = :source"
            ),
            args,
        )
        await conn.execute(
            text("DELETE FROM end_users WHERE id = :source"), {"source": body.source_id}
        )
        return await _load(conn, end_user_id)

"""Memory inspection surface (`/api/memories`) — long-term memory.

A workspace-scoped, RLS-confined CRUD over the pgvector-backed `agent_memories`
table (the `MemoryStore` default): list/filter durable facts, read one,
edit its text/metadata, or delete it. This is the human counterpart to the
automatic write paths (post-conversation extraction, the `memory.write` tool) —
an operator correcting or removing a bad memory, and the read side the GDPR
erase builds on.

Editing `text` re-embeds with the workspace default profile (the same
best-effort path as recall/extraction/the memory tools — no dedicated
memory-embed profile in v1); if embedding is unavailable the row is stored
text-only so recall never returns a fact whose stored vector no longer matches
its text. A metadata-only edit leaves the embedding intact.
"""

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["memories_router"]

memories_router = APIRouter(prefix="/api/memories", dependencies=[Depends(require_workspace)])

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200


class MemoryOut(BaseModel):
    id: str
    scope: str
    scope_key: str
    text: str
    embed_profile: str
    has_embedding: bool
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class MemoryPage(BaseModel):
    items: list[MemoryOut]


class MemoryUpdate(BaseModel):
    text: str | None = None
    metadata: dict[str, Any] | None = None


# `embedding IS NOT NULL` (never the vector itself — it is large and useless to
# a JSON client); `has_embedding` tells the UI whether the fact is recall-able.
_MEMORY_SELECT = (
    "SELECT id, scope, scope_key, text, embed_profile,"
    " (embedding IS NOT NULL) AS has_embedding, metadata, created_at, updated_at"
    " FROM agent_memories"
)


def _memory_out(row: object) -> MemoryOut:
    r = row
    raw = r.metadata  # type: ignore[attr-defined]
    metadata = json.loads(raw) if isinstance(raw, str) else (raw or {})
    return MemoryOut(
        id=str(r.id),  # type: ignore[attr-defined]
        scope=str(r.scope),  # type: ignore[attr-defined]
        scope_key=str(r.scope_key),  # type: ignore[attr-defined]
        text=str(r.text or ""),  # type: ignore[attr-defined]
        embed_profile=str(r.embed_profile or ""),  # type: ignore[attr-defined]
        has_embedding=bool(r.has_embedding),  # type: ignore[attr-defined]
        metadata=dict(metadata),
        created_at=r.created_at,  # type: ignore[attr-defined]
        updated_at=r.updated_at,  # type: ignore[attr-defined]
    )


async def _load(conn: AsyncConnection, memory_id: str) -> MemoryOut:
    row = (await conn.execute(text(f"{_MEMORY_SELECT} WHERE id = :id"), {"id": memory_id})).first()
    if row is None:
        raise ApiError(404, "not_found", f"memory {memory_id} not found")
    return _memory_out(row)


@memories_router.get("")
async def list_memories(
    ctx: WorkspaceDep,
    deps: DepsDep,
    scope: str | None = Query(default=None),
    scope_key: str | None = Query(default=None),
    q: str | None = Query(default=None, description="case-insensitive text filter"),
    limit: int = Query(default=_DEFAULT_LIMIT, ge=1, le=_MAX_LIMIT),
) -> MemoryPage:
    """List durable facts, most-recently-updated first. Optional `scope`,
    `scope_key`, and free-text `q` filters narrow the view (all RLS-scoped to
    the caller's workspace)."""
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    if scope:
        clauses.append("scope = :scope")
        params["scope"] = scope
    if scope_key:
        clauses.append("scope_key = :scope_key")
        params["scope_key"] = scope_key
    if q:
        clauses.append("text ILIKE :q")
        params["q"] = f"%{q}%"
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"{_MEMORY_SELECT}{where} ORDER BY updated_at DESC LIMIT :limit"
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (await conn.execute(text(sql), params)).all()
    return MemoryPage(items=[_memory_out(row) for row in rows])


@memories_router.get("/{memory_id}")
async def get_memory(memory_id: str, ctx: WorkspaceDep, deps: DepsDep) -> MemoryOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _load(conn, memory_id)


@memories_router.patch("/{memory_id}")
async def update_memory(
    memory_id: str, body: MemoryUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> MemoryOut:
    """Edit a memory's text and/or metadata. A text change re-embeds with the
    workspace default profile (best-effort → text-only on failure); a
    metadata-only change leaves the embedding untouched."""
    fields_set = body.model_fields_set
    async with _tx(deps, ctx.workspace_id) as conn:
        await _load(conn, memory_id)  # 404 (or other workspace) before any write
        if "text" in fields_set and body.text is not None:
            embedding, embed_profile = await _reembed(deps, ctx.workspace_id, body.text)
            await conn.execute(
                text(
                    "UPDATE agent_memories SET text = :text,"
                    " embedding = CAST(:embedding AS vector), embed_profile = :embed_profile,"
                    " updated_at = now() WHERE id = :id"
                ),
                {
                    "id": memory_id,
                    "text": body.text,
                    "embedding": embedding,
                    "embed_profile": embed_profile,
                },
            )
        if "metadata" in fields_set and body.metadata is not None:
            await conn.execute(
                text(
                    "UPDATE agent_memories SET metadata = CAST(:metadata AS jsonb),"
                    " updated_at = now() WHERE id = :id"
                ),
                {"id": memory_id, "metadata": json.dumps(body.metadata)},
            )
        return await _load(conn, memory_id)


@memories_router.delete("/{memory_id}", status_code=204, response_class=Response)
async def delete_memory(memory_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        result = await conn.execute(
            text("DELETE FROM agent_memories WHERE id = :id RETURNING id"), {"id": memory_id}
        )
        if result.first() is None:
            raise ApiError(404, "not_found", f"memory {memory_id} not found")
    return Response(status_code=204)


async def _reembed(deps: V1Deps, workspace_id: str, value: str) -> tuple[str | None, str]:
    """`(pgvector-literal | None, profile_name)` for an edited fact. Best-effort
    and honest: any failure (no crypto, no default profile, embed error) yields
    `(None, "")` so the row is stored text-only rather than keeping a vector
    that no longer matches its text (mirrors the recall/extraction gap)."""
    if deps.crypto is None:
        return None, ""
    try:
        from tamtree_ai.providers.embeddings import embed_texts

        from tamtree_server.models.resolver import PostgresModelResolver

        resolver = PostgresModelResolver(deps.db, deps.crypto)
        # The Embedding collection's head, not the workspace default — the
        # default is chat-only, and a chat model cannot serve `aembedding`.
        profile = await resolver.resolve_builtin(workspace_id, "embedding")
        if profile is None:
            return None, ""
        vectors = (await embed_texts(profile, [value])).vectors
        if not vectors:
            return None, ""
        literal = "[" + ",".join(repr(float(x)) for x in vectors[0]) + "]"
        return literal, str(profile.get("name") or "")
    except Exception:  # best-effort: an edit must not fail on embedding trouble
        return None, ""

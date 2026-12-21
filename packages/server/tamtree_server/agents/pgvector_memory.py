"""Pgvector-backed `MemoryStore` — the default, zero-extra-service
long-term / per-end-user memory store. Registered as a first-party plugin via
`tamtree.plugins` (`configure` runs at worker/API boot before
`registry.discover()`, mirroring the pgvector vector adapter and the envelope
credential provider).

Tenant isolation is unbypassable: every method sets `app.workspace_id`,
so FORCE RLS on `agent_memories` denies cross-workspace rows even if a caller
passes a forged `scope_key`. `agent_memories.embedding` is a dimensionless
pgvector `vector`, so one table holds memories embedded by
different profiles; recall ranks by exact cosine (`<=>`) over the rows whose
width matches the query embedding — the per-scope corpus (a person's durable
facts) is small, so no ANN index is needed.
"""

import json
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import PluginRegistrar
from tamtree_plugin_sdk.extensions import MemoryRecord
from tamtree_plugin_sdk.groups import GROUP_MEMORY_STORES

from tamtree_server.db.tenant import set_tenant

__all__ = ["PgVectorMemoryStore", "configure", "register"]

_engine: AsyncEngine | None = None


def configure(*, engine: AsyncEngine) -> None:
    """Called from API/worker boot before ``registry.discover()``."""
    global _engine
    _engine = engine


def register(registry: PluginRegistrar) -> None:
    if _engine is None:
        return
    registry.register(
        GROUP_MEMORY_STORES,
        "pgvector",
        PgVectorMemoryStore(_engine),
    )


def _vector_literal(embedding: Sequence[float]) -> str:
    """pgvector text input: ``[0.1,0.2,...]`` cast to ``vector`` in SQL."""
    return "[" + ",".join(repr(float(value)) for value in embedding) + "]"


class PgVectorMemoryStore:
    """Postgres + pgvector `MemoryStore` over the shared `agent_memories` table."""

    name = "pgvector"

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def _scoped(self, conn: AsyncConnection, workspace_id: str) -> None:
        await set_tenant(conn, workspace_id)

    async def write(self, workspace_id: str, record: MemoryRecord) -> None:
        """Upsert one memory. RLS + the id filter scope the write to the
        caller's workspace; a blank `record.id` gets a fresh uuid7."""
        embed_profile = str(record.metadata.get("embed_profile", ""))
        async with self._engine.begin() as conn:
            await self._scoped(conn, workspace_id)
            await conn.execute(
                text(
                    "INSERT INTO agent_memories"
                    " (id, workspace_id, scope, scope_key, text, embedding,"
                    " embed_profile, metadata)"
                    " VALUES (:id, :ws, :scope, :key, :text, CAST(:embedding AS vector),"
                    " :embed_profile, CAST(:metadata AS jsonb))"
                    " ON CONFLICT (id) DO UPDATE SET"
                    " text = EXCLUDED.text, embedding = EXCLUDED.embedding,"
                    " embed_profile = EXCLUDED.embed_profile, metadata = EXCLUDED.metadata,"
                    " updated_at = now()"
                ),
                {
                    "id": record.id or str(uuid7()),
                    "ws": workspace_id,
                    "scope": record.scope,
                    "key": record.scope_key,
                    "text": record.text,
                    "embedding": (
                        _vector_literal(record.embedding) if record.embedding is not None else None
                    ),
                    "embed_profile": embed_profile,
                    "metadata": json.dumps(record.metadata or {}),
                },
            )

    async def recall(
        self,
        workspace_id: str,
        scope: str,
        scope_key: str,
        query_embedding: list[float],
        k: int,
    ) -> list[MemoryRecord]:
        """Top-k durable facts for a scope key by exact cosine similarity.

        Only rows whose embedding width matches the query are compared (mixed
        widths cannot share a cosine ranking); RLS confines the read to the
        caller's workspace."""
        if not query_embedding or k <= 0:
            return []
        async with self._engine.begin() as conn:
            await self._scoped(conn, workspace_id)
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, scope, scope_key, text, metadata"
                        " FROM agent_memories"
                        " WHERE scope = :scope AND scope_key = :key AND workspace_id = :ws"
                        " AND embedding IS NOT NULL AND vector_dims(embedding) = :dim"
                        " ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"
                    ),
                    {
                        "scope": scope,
                        "key": scope_key,
                        "ws": workspace_id,
                        "dim": len(query_embedding),
                        "q": _vector_literal(query_embedding),
                        "k": k,
                    },
                )
            ).all()
        return [_record(row) for row in rows]

    async def erase(self, workspace_id: str, *, scope_key: str | None = None) -> None:
        """Delete memories for a subject (`scope_key`) — or, when `scope_key`
        is None, every memory in the workspace. RLS confines the delete to the
        caller's workspace. Used by the GDPR erase path."""
        async with self._engine.begin() as conn:
            await self._scoped(conn, workspace_id)
            await conn.execute(
                text(
                    "DELETE FROM agent_memories"
                    " WHERE workspace_id = :ws"
                    " AND (CAST(:key AS text) IS NULL OR scope_key = :key)"
                ),
                {"ws": workspace_id, "key": scope_key},
            )


def _record(row: object) -> MemoryRecord:
    r = row
    raw_meta = r.metadata  # type: ignore[attr-defined]
    metadata = json.loads(raw_meta) if isinstance(raw_meta, str) else (raw_meta or {})
    return MemoryRecord(
        id=str(r.id),  # type: ignore[attr-defined]
        scope=r.scope,  # type: ignore[attr-defined]
        scope_key=str(r.scope_key),  # type: ignore[attr-defined]
        text=str(r.text),  # type: ignore[attr-defined]
        embedding=None,
        metadata=metadata,
    )

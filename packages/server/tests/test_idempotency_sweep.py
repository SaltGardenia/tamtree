"""The daily maintenance tick deletes expired idempotency keys.

Run as the worker's own login (`tamtree_engine`: no DELETE grant on the
table, no RLS bypass), which is why the delete is a `SECURITY DEFINER`
function: this proves the worker can actually call it.
"""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.runs.partitions import PgPartitionMaintainer


async def _workspace_with_keys(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws, "slug": f"idem-{ws[:8]}"},
        )
        for key, expires in (
            ("expired-1", "now() - interval '1 day'"),
            ("expired-2", "now() - interval '1 minute'"),
            ("live", "now() + interval '1 day'"),
        ):
            await conn.execute(
                text(
                    "INSERT INTO idempotency_keys (workspace_id, key, result_json, expires_at)"
                    f" VALUES (:ws, :key, '{{}}'::jsonb, {expires})"
                ),
                {"ws": ws, "key": key},
            )
    return ws


async def _keys(admin_engine: AsyncEngine, ws: str) -> list[str]:
    async with admin_engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT key FROM idempotency_keys WHERE workspace_id = :ws ORDER BY key"),
            {"ws": ws},
        )
        return [str(row.key) for row in rows]


async def test_the_sweep_deletes_only_expired_keys(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace_with_keys(admin_engine)
    maintainer = PgPartitionMaintainer(engine_role_engine)

    while await maintainer.sweep_idempotency_keys(max_rows=1000):
        pass  # anything other tests left expired goes too

    assert await _keys(admin_engine, ws) == ["live"]


async def test_the_sweep_stops_at_its_batch(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace_with_keys(admin_engine)
    maintainer = PgPartitionMaintainer(engine_role_engine)

    assert await maintainer.sweep_idempotency_keys(max_rows=1) == 1
    while await maintainer.sweep_idempotency_keys(max_rows=1000):
        pass
    assert await _keys(admin_engine, ws) == ["live"]

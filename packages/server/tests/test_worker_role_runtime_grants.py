"""The grants matrix for `tamtree_engine`, the role the worker
actually connects as.

The companion to `test_app_role_admission_grants.py`, for the same reason: the
rest of the suite connects as the schema owner, where a missing grant is
invisible, so the statements the worker performs are run here under the real
role. Migration 0057 closes two gaps a plain `make worker` hit — the AI
harness's idempotency store (filed under `tamtree_ai`, but there is no
ai process: the harness runs inside the worker) and the boot report, whose
`ON CONFLICT DO UPDATE` needs SELECT on its own target.

The boot report is fail-open by design, so a test that only asserted "no
exception" would have passed throughout the outage. These assert the row lands.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.platform.idempotency import PostgresIdempotencyStore
from tamtree_server.plugins.plugin_set import plugin_set_hash, record_plugin_set_boot


async def _seed_workspace(admin_engine: AsyncEngine) -> str:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"ws-{ws_id[:8]}"},
        )
    return ws_id


@pytest.mark.asyncio
async def test_worker_role_dedups_a_side_effecting_tool_call(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`tool_runtime.execute` reaches the store as `tamtree_engine` on every
    side-effecting tool call — a miss, then the write, then the replay hit."""
    ws_id = await _seed_workspace(admin_engine)
    store = PostgresIdempotencyStore(engine_role_engine, workspace_id=ws_id)
    key = "wf-1:1:call-1"

    assert await store.get(key) is None
    await store.put(key, {"ok": True}, ttl_s=3600)
    assert await store.get(key) == {"ok": True}
    # The upsert half: a retry of the same call overwrites in place.
    await store.put(key, {"ok": True, "attempt": 2}, ttl_s=3600)
    assert await store.get(key) == {"ok": True, "attempt": 2}


@pytest.mark.asyncio
async def test_worker_role_caches_a_result_that_carries_nul(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Postgres `jsonb` refuses `\\u0000`. A fetched page carried one, and every
    write of that result failed the tool call; the store now drops it."""
    ws_id = await _seed_workspace(admin_engine)
    store = PostgresIdempotencyStore(engine_role_engine, workspace_id=ws_id)
    key = "wf-1:1:call-nul"

    await store.put(key, {"ok": True, "output": {"text": "a\x00b", "k\x00": ["c\x00"]}}, 3600)
    assert await store.get(key) == {"ok": True, "output": {"text": "ab", "k": ["c"]}}


@pytest.mark.asyncio
async def test_worker_role_boot_report_actually_lands(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The report is fail-open, so a dropped write is silent — and a
    worker running a divergent plugin set would look like one that never booted.
    Assert the row, and that a second boot upserts rather than conflicts."""
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM plugin_set_boot_reports WHERE component = 'worker'"))
    registry = PluginRegistry()
    registry.discover()

    lines = await record_plugin_set_boot(engine_role_engine, registry, component="worker")
    await record_plugin_set_boot(engine_role_engine, registry, component="worker")

    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT component, set_hash FROM plugin_set_boot_reports"
                    " WHERE component = 'worker'"
                )
            )
        ).all()
    assert [(row.component, row.set_hash) for row in rows] == [("worker", plugin_set_hash(lines))]


@pytest.mark.asyncio
async def test_worker_role_cannot_read_the_declared_plugin_set(
    engine_role_engine: AsyncEngine,
) -> None:
    """0055's posture, kept: a worker reports facts about itself and never makes
    a decision from the operator's desired state. 0057 widened the engine's read
    to the boot reports only."""
    async with engine_role_engine.connect() as conn:
        held = (
            await conn.execute(
                text("SELECT has_table_privilege('tamtree_engine', :t, 'SELECT')"),
                {"t": "plugin_set_revisions"},
            )
        ).scalar_one()
    assert not held, "tamtree_engine must not read plugin_set_revisions"

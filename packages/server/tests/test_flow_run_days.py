"""The listings' run statistics read
`flow_run_days`, which triggers on `runs` and `usage_ledger` keep exact and the
daily tick reconciles (migration 1795500000)."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.runs.partitions import PgPartitionMaintainer


@pytest.fixture
async def flow(admin_engine: AsyncEngine) -> tuple[str, str]:
    ws_id, flow_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"r13-{ws_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'r13 flow')"),
            {"id": flow_id, "ws": ws_id},
        )
    return ws_id, flow_id


async def _run(admin_engine: AsyncEngine, ws: str, flow_id: str, status: str = "queued") -> str:
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 3, CAST(:status AS run_status), 'api')"
            ),
            {"id": run_id, "ws": ws, "flow": flow_id, "status": status},
        )
    return run_id


async def _spend(admin_engine: AsyncEngine, ws: str, run_id: str, cost: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO usage_ledger (workspace_id, run_id, node_id, cost_usd)"
                " VALUES (:ws, :run, 'n1', CAST(:cost AS numeric))"
            ),
            {"ws": ws, "run": run_id, "cost": cost},
        )


async def _row(admin_engine: AsyncEngine, ws: str) -> Any:
    async with admin_engine.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT flow_version, runs, failed_runs, last_run_at, spend_usd"
                    " FROM flow_run_days WHERE workspace_id = :ws"
                ),
                {"ws": ws},
            )
        ).one_or_none()


async def test_runs_status_and_spend_move_the_day_row(
    admin_engine: AsyncEngine, flow: tuple[str, str]
) -> None:
    ws, flow_id = flow
    first = await _run(admin_engine, ws, flow_id)
    await _run(admin_engine, ws, flow_id, status="failed")
    await _spend(admin_engine, ws, first, "1.25")
    await _spend(admin_engine, ws, first, "0.75")
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE runs SET status = 'failed' WHERE id = :id"), {"id": first})
    row = await _row(admin_engine, ws)
    assert (row.flow_version, row.runs, row.failed_runs, Decimal(row.spend_usd)) == (
        3,
        2,
        2,
        Decimal("2.00"),
    )
    assert row.last_run_at is not None

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET status = 'succeeded' WHERE id = :id"), {"id": first}
        )
    assert (await _row(admin_engine, ws)).failed_runs == 1


async def test_deleting_runs_recomputes_the_row(
    admin_engine: AsyncEngine, flow: tuple[str, str]
) -> None:
    ws, flow_id = flow
    keep = await _run(admin_engine, ws, flow_id)
    gone = await _run(admin_engine, ws, flow_id, status="failed")
    await _spend(admin_engine, ws, keep, "1")
    await _spend(admin_engine, ws, gone, "4")
    async with admin_engine.begin() as conn:  # the ledger row goes by FK cascade
        await conn.execute(text("DELETE FROM runs WHERE id = :id"), {"id": gone})
    row = await _row(admin_engine, ws)
    assert (row.runs, row.failed_runs, Decimal(row.spend_usd)) == (1, 0, Decimal("1"))


async def test_deleting_the_flow_takes_its_rollup_with_it(
    admin_engine: AsyncEngine, flow: tuple[str, str]
) -> None:
    ws, flow_id = flow
    await _run(admin_engine, ws, flow_id)
    async with admin_engine.begin() as conn:  # runs cascade first; no FK trip
        await conn.execute(text("DELETE FROM flows WHERE id = :id"), {"id": flow_id})
    assert await _row(admin_engine, ws) is None


async def test_the_daily_tick_corrects_a_row_that_drifted(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, flow: tuple[str, str]
) -> None:
    ws, flow_id = flow
    run_id = await _run(admin_engine, ws, flow_id)
    await _spend(admin_engine, ws, run_id, "2")
    maintainer = PgPartitionMaintainer(engine_role_engine)
    await maintainer.reconcile_flow_run_days(days=2)  # settle anything else in the db
    assert await maintainer.reconcile_flow_run_days(days=2) == 0

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flow_run_days SET runs = 99, spend_usd = 0 WHERE workspace_id = :ws"),
            {"ws": ws},
        )
    assert await maintainer.reconcile_flow_run_days(days=2) >= 1
    row = await _row(admin_engine, ws)
    assert (row.runs, Decimal(row.spend_usd)) == (1, Decimal("2"))


async def test_a_runtime_role_insert_under_another_tenant_lands_on_the_runs_tenant(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, flow: tuple[str, str]
) -> None:
    """The trigger writes under the run's own workspace and restores the
    caller's setting, as the does."""
    ws, flow_id = flow
    run_id = str(uuid.uuid4())
    async with engine_role_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, trigger_type)"
                " VALUES (:id, :ws, :flow, 3, 'api')"
            ),
            {"id": run_id, "ws": ws, "flow": flow_id},
        )
        after = await conn.scalar(text("SELECT current_setting('app.workspace_id', true)"))
    assert after == ws
    assert (await _row(admin_engine, ws)).runs == 1

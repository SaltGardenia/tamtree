"""The budget gate reads a month-to-date total
that a trigger on `usage_ledger` keeps, and the daily tick reconciles."""

import importlib.util
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import tamtree_server
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.models.budget_gate import BUDGET_EXCEEDED_CODE, budget_block
from tamtree_server.models.cost_bands import UNPRICED_PREDICATE
from tamtree_server.runs.partitions import PgPartitionMaintainer

from .test_budgets_api import _insert_usage

_MIGRATION = (
    Path(tamtree_server.__file__).parent
    / "migrations"
    / "versions"
    / "1795400000_usage_month_totals.py"
)


def test_the_trigger_counts_unpriced_calls_as_the_screens_do() -> None:
    """The trigger froze `UNPRICED_PREDICATE` at its revision. If the
    predicate changes, a new migration must replace the trigger function."""
    spec = importlib.util.spec_from_file_location("_r5_migration", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.UNPRICED == UNPRICED_PREDICATE


@pytest.fixture
async def workspace_id(admin_engine: AsyncEngine) -> str:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"r5-{ws_id[:8]}"},
        )
    return ws_id


async def _total(admin_engine: AsyncEngine, workspace_id: str) -> Any:
    async with admin_engine.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT spend_usd, unpriced_calls, ledger_rows FROM usage_month_totals"
                    " WHERE workspace_id = :ws"
                    " AND month = (date_trunc('month', now() AT TIME ZONE 'UTC'))::date"
                ),
                {"ws": workspace_id},
            )
        ).one_or_none()


async def test_each_ledger_insert_moves_the_month_total(
    admin_engine: AsyncEngine, workspace_id: str
) -> None:
    assert await _total(admin_engine, workspace_id) is None
    await _insert_usage(admin_engine, workspace_id, tokens_in=10, tokens_out=5, cost_usd="1.25")
    await _insert_usage(
        admin_engine,
        workspace_id,
        tokens_in=1000,
        tokens_out=500,
        cost_usd=None,
        cost_source="unpriced",
    )
    total = await _total(admin_engine, workspace_id)
    assert (Decimal(total.spend_usd), total.unpriced_calls, total.ledger_rows) == (
        Decimal("1.25"),
        1,
        2,
    )


async def test_the_gate_blocks_on_the_total(admin_engine: AsyncEngine, workspace_id: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO budgets (workspace_id, monthly_limit_usd, enabled)"
                " VALUES (:ws, 1, true)"
            ),
            {"ws": workspace_id},
        )
    async with admin_engine.begin() as conn:
        assert await budget_block(conn, workspace_id) is None
    await _insert_usage(admin_engine, workspace_id, tokens_in=10, tokens_out=5, cost_usd="1.5")
    async with admin_engine.begin() as conn:
        block = await budget_block(conn, workspace_id)
    assert block is not None and block.code == BUDGET_EXCEEDED_CODE


async def test_the_daily_tick_corrects_a_total_that_drifted(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, workspace_id: str
) -> None:
    await _insert_usage(admin_engine, workspace_id, tokens_in=10, tokens_out=5, cost_usd="2")
    maintainer = PgPartitionMaintainer(engine_role_engine)
    await maintainer.reconcile_usage_month_totals()  # settle anything else in the db
    assert await maintainer.reconcile_usage_month_totals() == 0

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE usage_month_totals SET spend_usd = 999 WHERE workspace_id = :ws"),
            {"ws": workspace_id},
        )
    assert await maintainer.reconcile_usage_month_totals() >= 1
    total = await _total(admin_engine, workspace_id)
    assert Decimal(total.spend_usd) == Decimal("2")


async def test_a_runtime_role_insert_under_its_tenant_moves_the_total(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, workspace_id: str
) -> None:
    """The worker's own path: a non-owner role, RLS in force, no write grant
    on the totals table. The SECURITY DEFINER trigger does the write."""
    from tamtree_server.db.tenant import tenant_tx

    async with tenant_tx(engine_role_engine, workspace_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO usage_ledger (workspace_id, node_id, provider, model,"
                " tokens_in, tokens_out, cost_usd, cost_source)"
                " VALUES (:ws, 'n1', 'p', 'm', 1, 1, 0.5, 'listed')"
            ),
            {"ws": workspace_id},
        )
    total = await _total(admin_engine, workspace_id)
    assert Decimal(total.spend_usd) == Decimal("0.5")

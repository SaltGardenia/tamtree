"""Unpriced spend blocks a budget above
an allowance.

The bug being closed is subtle and expensive. `cost_usd` is NULL for a call no
rung of the pricing ladder could price; `SUM` skips NULLs; so the budget's
month-to-date total does not move for those calls at all. A workspace with a
$100 cap running a model nobody has priced spends without limit while the meter
reads zero — which is the original bug standing in the one place
it costs real money.

These tests exercise `budget_gate.budget_block` directly rather than through an
admission route: the policy now has two reasons to refuse and three surfaces
that consume it (`v1.check_budget`, `mcp_server`, `PostgresRunStore`), and what
matters is that they are all reading one predicate. `test_budget_402` covers the
HTTP wiring.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_server.models.budget_gate import (
    BUDGET_EXCEEDED_CODE,
    UNPRICED_BLOCKED_CODE,
    BudgetBlock,
    budget_block,
)

from .test_budgets_api import _insert_usage


@pytest.fixture
async def workspace_id(admin_engine: AsyncEngine) -> str:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"budgetgate-{ws_id[:8]}"},
        )
    return ws_id


async def _seed_budget(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    limit: str = "100",
    enabled: bool = True,
    unpriced_block_count: int = 0,
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO budgets (workspace_id, monthly_limit_usd, enabled,"
                " unpriced_block_count)"
                " VALUES (:ws, :limit, :enabled, :allowance)"
            ),
            {
                "ws": workspace_id,
                "limit": limit,
                "enabled": enabled,
                "allowance": unpriced_block_count,
            },
        )


async def _block(admin_engine: AsyncEngine, workspace_id: str) -> BudgetBlock | None:
    """The gate as an admission surface calls it — inside one transaction. The
    admin role bypasses RLS, and the predicate filters on `workspace_id`
    itself, so no session context is needed here."""
    conn: AsyncConnection
    async with admin_engine.begin() as conn:
        return await budget_block(conn, workspace_id)


async def _insert_unpriced(admin_engine: AsyncEngine, workspace_id: str, count: int) -> None:
    for _ in range(count):
        await _insert_usage(
            admin_engine,
            workspace_id,
            tokens_in=1000,
            tokens_out=500,
            cost_usd=None,
            cost_source="unpriced",
        )


async def test_no_budget_row_never_blocks(admin_engine: AsyncEngine, workspace_id: str) -> None:
    await _insert_unpriced(admin_engine, workspace_id, 4)
    assert await _block(admin_engine, workspace_id) is None


async def test_disabled_budget_never_blocks(admin_engine: AsyncEngine, workspace_id: str) -> None:
    await _seed_budget(admin_engine, workspace_id, enabled=False, unpriced_block_count=1)
    await _insert_unpriced(admin_engine, workspace_id, 5)
    assert await _block(admin_engine, workspace_id) is None


async def test_spend_over_the_cap_still_blocks_as_before(
    admin_engine: AsyncEngine, workspace_id: str
) -> None:
    await _seed_budget(admin_engine, workspace_id, limit="1")
    await _insert_usage(
        admin_engine, workspace_id, tokens_in=10, tokens_out=5, cost_usd="2.0000000000"
    )
    block = await _block(admin_engine, workspace_id)
    assert block is not None
    assert block.code == BUDGET_EXCEEDED_CODE


async def test_unpriced_calls_do_not_block_when_the_allowance_is_zero(
    admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """The default, and the reason it is the default: the gate is retroactive,
    so a workspace that has been running an unpriced model all month must not
    find its runs stopped by an upgrade."""
    await _seed_budget(admin_engine, workspace_id, unpriced_block_count=0)
    await _insert_unpriced(admin_engine, workspace_id, 6)
    assert await _block(admin_engine, workspace_id) is None


async def test_unpriced_calls_block_at_the_allowance(
    admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """The heart of decision 1. Spend is nowhere near the cap — it is *zero*,
    because unpriced rows carry NULL and sum to nothing — and the run is refused
    anyway, because that zero is not a measurement."""
    await _seed_budget(admin_engine, workspace_id, limit="100", unpriced_block_count=3)
    await _insert_unpriced(admin_engine, workspace_id, 2)
    assert await _block(admin_engine, workspace_id) is None

    await _insert_unpriced(admin_engine, workspace_id, 1)
    block = await _block(admin_engine, workspace_id)
    assert block is not None
    assert block.code == UNPRICED_BLOCKED_CODE
    # The message carries the count, and points at the fix that actually works.
    assert "3 model calls" in block.message
    assert "add a price row" in block.message


async def test_the_spent_cap_is_reported_before_the_unpriced_allowance(
    admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """Both conditions true at once. A workspace that is simply out of money
    should be told that — raising the unpriced allowance would not help it."""
    await _seed_budget(admin_engine, workspace_id, limit="1", unpriced_block_count=1)
    await _insert_usage(
        admin_engine, workspace_id, tokens_in=10, tokens_out=5, cost_usd="5.0000000000"
    )
    await _insert_unpriced(admin_engine, workspace_id, 4)
    block = await _block(admin_engine, workspace_id)
    assert block is not None
    assert block.code == BUDGET_EXCEEDED_CODE


async def test_a_priced_call_is_not_counted_against_the_allowance(
    admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """The count is `cost_bands.UNPRICED_PREDICATE` — the same one the Budgets
    page, the dashboard and `/settings/pricing` show. A gate that counted
    differently from the screen that sends you to fix it is worse than no gate."""
    await _seed_budget(admin_engine, workspace_id, unpriced_block_count=2)
    for source in ("billed", "listed", "catalog", "free"):
        await _insert_usage(
            admin_engine,
            workspace_id,
            tokens_in=100,
            tokens_out=50,
            cost_usd="0.1000000000",
            cost_source=source,
        )
    assert await _block(admin_engine, workspace_id) is None


async def test_a_legacy_row_that_spent_tokens_and_cost_zero_counts(
    admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """Rows written before carry `cost_source IS NULL`. One that spent tokens
    and recorded a zero is the live bug's own footprint — "we do not know" is
    the honest reading, and it is the conservative one for a gate."""
    await _seed_budget(admin_engine, workspace_id, unpriced_block_count=2)
    for _ in range(2):
        await _insert_usage(
            admin_engine,
            workspace_id,
            tokens_in=500,
            tokens_out=200,
            cost_usd="0",
            cost_source=None,
        )
    block = await _block(admin_engine, workspace_id)
    assert block is not None
    assert block.code == UNPRICED_BLOCKED_CODE


async def test_a_legacy_step_that_never_called_a_model_does_not_count(
    admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """The other half of that predicate, and the reason it is narrow: most
    NULL-sourced history is steps that spent no tokens at all. Counting those
    would inflate the very number the refusal quotes."""
    await _seed_budget(admin_engine, workspace_id, unpriced_block_count=2)
    for _ in range(5):
        await _insert_usage(
            admin_engine,
            workspace_id,
            tokens_in=0,
            tokens_out=0,
            cost_usd="0",
            cost_source=None,
        )
    assert await _block(admin_engine, workspace_id) is None

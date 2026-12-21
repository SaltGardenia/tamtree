"""Crew step mode: `run_cost_reservations` and `PostgresRunStore`'s
`reserve_cost` / `release_cost`.

A step reserves its estimated cost before its model call. The run row's lock
serializes the run's reservations, so spend plus every live reservation never
passes the cap however many members run at once. The table carries the
RLS template, and only the engine role may touch it."""

import asyncio
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import StepRecord
from tamtree_server.runs.store import PostgresRunStore


@pytest.fixture
def store(engine_role_engine: AsyncEngine) -> PostgresRunStore:
    return PostgresRunStore(engine_role_engine)


async def _seed(admin_engine: AsyncEngine) -> tuple[str, str]:
    ws_id, flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"reserve-{ws_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'crew')"),
            {"id": flow_id, "ws": ws_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 'running', 'api')"
            ),
            {"id": run_id, "ws": ws_id, "flow": flow_id},
        )
    return ws_id, run_id


@pytest.fixture
async def seeded_run(admin_engine: AsyncEngine) -> tuple[str, str]:
    return await _seed(admin_engine)


async def _rows(admin_engine: AsyncEngine, run_id: str) -> dict[str, Decimal]:
    async with admin_engine.begin() as conn:
        result = await conn.execute(
            text(
                "SELECT reservation_key, amount_usd FROM run_cost_reservations"
                " WHERE run_id = :run_id"
            ),
            {"run_id": run_id},
        )
        return {str(row[0]): Decimal(row[1]) for row in result}


async def _spend(store: PostgresRunStore, ws_id: str, run_id: str, cost: str) -> None:
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="crew-usage:0",
            node_type="crew.usage",
            step_index=0,
            status="succeeded",
            attempt=1,
            tokens_in=10,
            tokens_out=5,
            cost_usd=Decimal(cost),
            cost_source="listed",
            provider="openai",
            model="gpt-test",
        )
    )


async def test_a_reservation_that_fits_is_held_and_one_that_does_not_is_refused(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    await _spend(store, ws_id, run_id, "0.40")

    assert await store.reserve_cost(ws_id, run_id, "step-a", 0.30, cap_usd=1.0)
    # 0.40 spent + 0.30 held + 0.35 > 1.00
    assert not await store.reserve_cost(ws_id, run_id, "step-b", 0.35, cap_usd=1.0)
    assert await _rows(admin_engine, run_id) == {"step-a": Decimal("0.3")}


async def test_a_retried_step_replaces_its_own_reservation(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """The key is the step's: a retry's estimate replaces the first
    attempt's instead of being counted beside it."""
    ws_id, run_id = seeded_run
    assert await store.reserve_cost(ws_id, run_id, "step-a", 0.6, cap_usd=1.0)
    assert await store.reserve_cost(ws_id, run_id, "step-a", 0.9, cap_usd=1.0)
    assert await _rows(admin_engine, run_id) == {"step-a": Decimal("0.9")}


async def test_release_drops_one_reservation_or_all_of_a_run_s(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    for key in ("step-a", "step-b", "step-c"):
        assert await store.reserve_cost(ws_id, run_id, key, 0.1, cap_usd=1.0)
    await store.release_cost(ws_id, run_id, "step-b")
    assert set(await _rows(admin_engine, run_id)) == {"step-a", "step-c"}
    await store.release_cost(ws_id, run_id)
    assert await _rows(admin_engine, run_id) == {}


async def test_the_prefix_scopes_the_spend_a_reservation_counts(
    store: PostgresRunStore, seeded_run: tuple[str, str]
) -> None:
    """As before: a Crew step's cap counts its own prefix's spend, not the
    parent pipeline's."""
    ws_id, run_id = seeded_run
    await _spend(store, ws_id, run_id, "5")  # `crew-usage:0`, outside `ask.`
    assert await store.reserve_cost(ws_id, run_id, "ask.step", 0.5, cap_usd=1.0, step_prefix="ask.")


async def test_parallel_reservations_never_pass_the_cap_together(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """The point: six members ask at once for room that fits two. The
    run row's lock makes them take turns, so exactly two are held."""
    ws_id, run_id = seeded_run
    granted = await asyncio.gather(
        *(store.reserve_cost(ws_id, run_id, f"m-{n}", 0.4, cap_usd=1.0) for n in range(6))
    )
    assert sum(granted) == 2
    assert sum((await _rows(admin_engine, run_id)).values()) == Decimal("0.8")


async def test_another_workspace_sees_and_reserves_nothing(
    store: PostgresRunStore,
    seeded_run: tuple[str, str],
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
) -> None:
    """RLS binds the engine role. A run id from another workspace is
    neither readable nor reservable."""
    ws_id, run_id = seeded_run
    other_ws, _ = await _seed(admin_engine)
    assert await store.reserve_cost(ws_id, run_id, "step-a", 0.1, cap_usd=1.0)

    assert not await store.reserve_cost(other_ws, run_id, "step-x", 0.1, cap_usd=1.0)
    async with engine_role_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": other_ws}
        )
        seen = (await conn.execute(text("SELECT count(*) FROM run_cost_reservations"))).scalar_one()
    assert seen == 0
    await store.release_cost(other_ws, run_id)  # a no-op across the boundary
    assert set(await _rows(admin_engine, run_id)) == {"step-a"}


async def test_the_app_role_has_no_access(app_engine: AsyncEngine) -> None:
    """Only the worker's run store reserves; the app never touches spend."""
    async with app_engine.begin() as conn:
        with pytest.raises(DBAPIError, match="permission denied"):
            await conn.execute(text("SELECT 1 FROM run_cost_reservations"))


async def test_deleting_the_run_takes_its_reservations(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    assert await store.reserve_cost(ws_id, run_id, "step-a", 0.1, cap_usd=1.0)
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM runs WHERE id = :id"), {"id": run_id})
    assert await _rows(admin_engine, run_id) == {}


async def test_the_largest_output_is_read_per_agent(
    store: PostgresRunStore, seeded_run: tuple[str, str]
) -> None:
    """Crew economy: the most one step of an agent wrote — the lead's rows,
    or a member's across its delegations — never a summary row's or another
    agent's."""
    ws_id, run_id = seeded_run

    async def wrote(node_id: str, tokens_out: int) -> None:
        await store.record_step(
            StepRecord(
                run_id=run_id,
                workspace_id=ws_id,
                node_id=node_id,
                node_type="crew.usage",
                step_index=0,
                status="succeeded",
                attempt=1,
                tokens_in=10,
                tokens_out=tokens_out,
                cost_usd=Decimal("0.01"),
                cost_source="listed",
                provider="openai",
                model="gpt-test",
            )
        )

    assert await store.largest_output_tokens(ws_id, run_id, member=None) == 0
    await wrote("crew-usage:0", 300)
    await wrote("crew-usage:1", 900)
    await wrote("crew-usage:1:lead-summary", 5_000)
    await wrote("crew-usage:m:1:call-a:0:researcher", 20_000)
    await wrote("crew-usage:m:3:call-b:2:researcher", 12_000)
    await wrote("crew-usage:m:1:call-c:0:writer", 7_000)
    await wrote("crew-usage:m:1:call-a:1:researcher-summary", 40_000)

    assert await store.largest_output_tokens(ws_id, run_id, member=None) == 900
    assert await store.largest_output_tokens(ws_id, run_id, member="researcher") == 20_000
    assert await store.largest_output_tokens(ws_id, run_id, member="writer") == 7_000
    assert await store.largest_output_tokens(ws_id, run_id, member="editor") == 0

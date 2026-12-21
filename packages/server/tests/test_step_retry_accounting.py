"""Decision 5: a step that retries spends more than once, and both the ledger
and the step row now say so.

The defect these lock down. A step's spend was keyed on `(run_id, node_id)` in
two places that disagreed about which attempt won: `usage_ledger` deduplicated
with `INSERT … WHERE NOT EXISTS` and kept the **first** attempt, `run_steps`
upserted with plain assignment and kept the **last**. A node that failed twice
and succeeded on the third try spent three times, ledgered once, reported once,
and the two surviving numbers came from different attempts.

There is a second, quieter half to it. `record_step` is called twice per attempt
— `running` on the way in, terminal on the way out — and the opening write
carries no usage. Under assignment, attempt 2's `running` write **zeroed** what
attempt 1 had spent before attempt 2 had spent anything. So even the last-attempt
figure was only right if nothing else happened to write in between.

What replaces it: `usage_ledger.attempt` (migration 0098) makes the dedupe guard
able to tell a redelivered activity from a genuine second run of the node, and
`run_steps` adds to its usage columns exactly when that guard writes a row —
never on a `running` write, and never twice for one attempt.
"""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import StepRecord
from tamtree_server.runs.store import PostgresRunStore

NODE = "n1"


@pytest.fixture
def store(engine_role_engine: AsyncEngine) -> PostgresRunStore:
    return PostgresRunStore(engine_role_engine)


@pytest.fixture
async def seeded_run(admin_engine: AsyncEngine) -> tuple[str, str]:
    ws_id, flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"retry-{ws_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'retry flow')"),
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


def _running(ws_id: str, run_id: str, attempt: int) -> StepRecord:
    """The opening write of one attempt: no usage, and it must not disturb any."""
    return StepRecord(
        run_id=run_id,
        workspace_id=ws_id,
        node_id=NODE,
        node_type="tamtree.llm_chat",
        step_index=0,
        status="running",
        attempt=attempt,
    )


def _terminal(
    ws_id: str,
    run_id: str,
    attempt: int,
    *,
    status: str = "failed",
    tokens_in: int = 100,
    tokens_out: int = 50,
    cost_usd: Decimal | None = Decimal("0.2500000000"),
    cost_source: str | None = "listed",
) -> StepRecord:
    return StepRecord(
        run_id=run_id,
        workspace_id=ws_id,
        node_id=NODE,
        node_type="tamtree.llm_chat",
        step_index=0,
        status=status,  # type: ignore[arg-type]
        attempt=attempt,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        cost_source=cost_source,
        provider="openai",
        model="gpt-test",
    )


async def _ledger(admin_engine: AsyncEngine, run_id: str) -> list[dict[str, Any]]:
    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT attempt, tokens_in, tokens_out, cost_usd, cost_source"
                    " FROM usage_ledger WHERE run_id = :run ORDER BY attempt"
                ),
                {"run": run_id},
            )
        ).mappings()
    return [dict(row) for row in rows]


async def _step(admin_engine: AsyncEngine, run_id: str) -> dict[str, object]:
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT status, tokens_in, tokens_out, cost_usd, cost_source"
                    " FROM run_steps WHERE run_id = :run AND node_id = :node"
                ),
                {"run": run_id, "node": NODE},
            )
        ).mappings()
    return dict(row.one())


async def test_three_attempts_ledger_three_rows_and_the_step_sums_them(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """The headline case: fail, fail, succeed. Every attempt's spend is real and
    every attempt's spend is now counted — once."""
    ws_id, run_id = seeded_run
    for attempt in (1, 2):
        await store.record_step(_running(ws_id, run_id, attempt))
        await store.record_step(_terminal(ws_id, run_id, attempt))
    await store.record_step(_running(ws_id, run_id, 3))
    await store.record_step(_terminal(ws_id, run_id, 3, status="succeeded"))

    ledger = await _ledger(admin_engine, run_id)
    assert [row["attempt"] for row in ledger] == [1, 2, 3]
    assert sum(int(row["tokens_in"]) for row in ledger) == 300

    step = await _step(admin_engine, run_id)
    assert step["status"] == "succeeded"
    # The step row and the ledger agree, which is the property that was broken:
    # before this, the ledger held attempt 1's 100 and the step held attempt 3's.
    assert step["tokens_in"] == 300
    assert step["tokens_out"] == 150
    assert Decimal(str(step["cost_usd"])) == Decimal("0.75")


async def test_the_opening_write_of_a_retry_does_not_zero_what_was_spent(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """The quiet half of the bug, isolated. Attempt 2 has started and spent
    nothing yet; the step must still report attempt 1's spend, not zero."""
    ws_id, run_id = seeded_run
    await store.record_step(_running(ws_id, run_id, 1))
    await store.record_step(_terminal(ws_id, run_id, 1))

    await store.record_step(_running(ws_id, run_id, 2))

    step = await _step(admin_engine, run_id)
    assert step["status"] == "running"
    assert step["tokens_in"] == 100
    assert Decimal(str(step["cost_usd"])) == Decimal("0.25")


async def test_a_redelivered_attempt_is_counted_once(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """What the dedupe guard is actually for: Temporal redelivering an activity
    that already committed. Same attempt number, so it is the same spend — the
    ledger keeps one row and the step row does not double."""
    ws_id, run_id = seeded_run
    await store.record_step(_running(ws_id, run_id, 1))
    for _ in range(3):
        await store.record_step(_terminal(ws_id, run_id, 1))

    assert len(await _ledger(admin_engine, run_id)) == 1
    step = await _step(admin_engine, run_id)
    assert step["tokens_in"] == 100
    assert Decimal(str(step["cost_usd"])) == Decimal("0.25")


async def test_usage_totals_matches_the_ledger_across_attempts(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """`usage_totals` sums `run_steps` and the budget sums `usage_ledger`. They
    are two different queries over two different tables and they have to give
    the same answer, or a workspace's cap and its run tree tell different
    stories about the same money."""
    ws_id, run_id = seeded_run
    for attempt in (1, 2):
        await store.record_step(_running(ws_id, run_id, attempt))
        await store.record_step(_terminal(ws_id, run_id, attempt))

    totals = await store.usage_totals(ws_id, run_id)
    ledger = await _ledger(admin_engine, run_id)
    assert totals.tokens_in == sum(int(row["tokens_in"]) for row in ledger) == 200
    assert (
        totals.total_cost_usd
        == sum(Decimal(str(row["cost_usd"])) for row in ledger)
        == Decimal("0.5")
    )


async def test_an_unpriced_attempt_drops_the_label_without_erasing_the_total(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """Attempt 1 could not be priced, attempt 2 could. The money that *is* known
    stays on the row — but the row must stop claiming to be exact, or a total
    missing one attempt's cost reads as the whole bill. Same rule `_price_usage`
    applies within an attempt, applied across them."""
    ws_id, run_id = seeded_run
    await store.record_step(_running(ws_id, run_id, 1))
    await store.record_step(_terminal(ws_id, run_id, 1, cost_usd=None, cost_source="unpriced"))
    await store.record_step(_running(ws_id, run_id, 2))
    await store.record_step(_terminal(ws_id, run_id, 2, status="succeeded"))

    step = await _step(admin_engine, run_id)
    assert Decimal(str(step["cost_usd"])) == Decimal("0.25")
    assert step["cost_source"] == "unpriced"
    assert step["tokens_in"] == 200  # both attempts' tokens are known


async def test_the_weakest_label_wins_and_a_stronger_one_cannot_take_it_back(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    await store.record_step(_running(ws_id, run_id, 1))
    await store.record_step(_terminal(ws_id, run_id, 1, cost_source="catalog"))
    await store.record_step(_terminal(ws_id, run_id, 2, cost_source="billed"))

    assert (await _step(admin_engine, run_id))["cost_source"] == "catalog"


async def test_a_step_that_never_called_a_model_ledgers_nothing(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """The common case, and the one the accumulation must not disturb: no ledger
    row, no cost, and `cost_usd` stays NULL rather than becoming a zero nobody
    can tell from a free call."""
    ws_id, run_id = seeded_run
    await store.record_step(_running(ws_id, run_id, 1))
    await store.record_step(
        _terminal(
            ws_id,
            run_id,
            1,
            status="succeeded",
            tokens_in=0,
            tokens_out=0,
            cost_usd=None,
            cost_source=None,
        )
    )

    assert await _ledger(admin_engine, run_id) == []
    step = await _step(admin_engine, run_id)
    assert step["tokens_in"] == 0
    assert step["cost_usd"] is None
    assert step["cost_source"] is None


async def test_an_unpriced_call_with_no_tokens_still_reaches_the_ledger(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """A speech or video generation whose price lookup never answered carries
    no tokens and no cost — only the `unpriced` label. Gating the ledger on
    tokens or cost dropped it, so `unpriced_block_count` could never see it and
    the run read `free`."""
    ws_id, run_id = seeded_run
    await store.record_step(_running(ws_id, run_id, 1))
    await store.record_step(
        _terminal(
            ws_id,
            run_id,
            1,
            status="succeeded",
            tokens_in=0,
            tokens_out=0,
            cost_usd=None,
            cost_source="unpriced",
        )
    )

    ledger = await _ledger(admin_engine, run_id)
    assert [(row["cost_usd"], row["cost_source"]) for row in ledger] == [(None, "unpriced")]
    step = await _step(admin_engine, run_id)
    assert step["cost_usd"] is None
    assert step["cost_source"] == "unpriced"


async def test_spent_usd_sums_only_the_steps_under_a_prefix(
    store: PostgresRunStore, seeded_run: tuple[str, str]
) -> None:
    """A Crew step's cost cap counts that step's rows — its lead, members
    and pipeline-as-tool children, all under its prefix — and not the parent
    pipeline's. The prefix is matched literally: `_` in a node id is not a
    wildcard."""
    ws_id, run_id = seeded_run

    async def spend(node_id: str, cost: str) -> None:
        record = _terminal(ws_id, run_id, 1, status="succeeded", cost_usd=Decimal(cost))
        await store.record_step(record.model_copy(update={"node_id": node_id}))

    await spend("ask_crew.crew-usage:0", "0.30")
    await spend("ask_crew.pipe2.enrich", "0.20")
    await spend("askXcrew.other", "5")
    await spend("summarise", "9")

    assert await store.spent_usd(ws_id, run_id, step_prefix="ask_crew.") == pytest.approx(0.5)
    assert await store.spent_usd(ws_id, run_id) == pytest.approx(14.5)

"""Store-level acceptance for the polling exactly-once core:
`create_polled_run` creates the run(s) and advances `trigger_state` in one
transaction, is idempotent per fire, and skips (never fails) at the
concurrency cap; `poll_fire_runs` recovers a committed fire; `load_poll_trigger`
/ `record_trigger_state` round-trip the durable state.

These exercise `PostgresRunStore` directly (no Temporal) so the admission +
cursor-advance atomicity is asserted precisely."""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import PolledRunSpec
from tamtree_kernel.ids import uuid7
from tamtree_server.runs.store import PostgresRunStore

from .test_concurrency_quota import (
    _audit_actions,
    _run_count,
    _seed_active_flow,
    _seed_live_run,
    _seed_workspace,
)


@pytest.fixture
def store(engine_role_engine: AsyncEngine) -> PostgresRunStore:
    return PostgresRunStore(engine_role_engine)


async def _seed_poll_trigger(
    admin_engine: AsyncEngine,
    ws_id: str,
    flow_id: str,
    *,
    config: dict[str, Any] | None = None,
    kind: str = "polling",
) -> str:
    """A trigger row + its seeded (un-baselined) trigger_state row. Registration
    seeds the state row for every kind, so `kind` selects one."""
    trigger_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO triggers (id, workspace_id, flow_id, type, config)"
                " VALUES (:id, :ws, :flow, CAST(:kind AS trigger_kind), CAST(:config AS jsonb))"
            ),
            {
                "id": trigger_id,
                "ws": ws_id,
                "flow": flow_id,
                "kind": kind,
                "config": _json(config or {}),
            },
        )
        await conn.execute(
            text("INSERT INTO trigger_state (trigger_id, workspace_id) VALUES (:tid, :ws)"),
            {"tid": trigger_id, "ws": ws_id},
        )
    return trigger_id


def _json(value: dict[str, Any]) -> str:
    return json.dumps(value)


async def _state(admin_engine: AsyncEngine, trigger_id: str) -> dict[str, Any]:
    async with admin_engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT last_status, last_error, fired_count, filtered_count,"
                        " cursor, seen_keys, last_sample"
                        " FROM trigger_state WHERE trigger_id = :tid"
                    ),
                    {"tid": trigger_id},
                )
            )
            .mappings()
            .first()
        )
    assert row is not None
    return dict(row)


def _spec(idempotency_key: str) -> PolledRunSpec:
    run_id = str(uuid7())
    return PolledRunSpec(
        run_id=run_id, idempotency_key=idempotency_key, input_ref=f"ws/x/runs/{run_id}/trigger.json"
    )


async def test_creates_run_and_advances_state_atomically(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow)
    spec = _spec("poll:wf-1:0")

    created = await store.create_polled_run(
        ws,
        flow,
        trigger,
        specs=[spec],
        cursor={"baselined": True},
        seen_keys=["a", "b"],
        sample={"item": {"id": "b"}},
    )

    assert created is not None and len(created) == 1
    assert created[0].run_id == spec.run_id
    async with admin_engine.connect() as conn:
        run = (
            await conn.execute(
                text("SELECT trigger_type, input_ref FROM runs WHERE id = :id"),
                {"id": spec.run_id},
            )
        ).first()
    assert run is not None and run.trigger_type == "polling"
    assert run.input_ref == spec.input_ref
    state = await _state(admin_engine, trigger)
    assert state["last_status"] == "ok"
    assert state["fired_count"] == 1
    assert list(state["seen_keys"]) == ["a", "b"]
    assert state["cursor"] == {"baselined": True}


async def test_run_creating_fire_still_records_filter_outcome(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    """A fire that creates runs can also have dropped items — and a
    *broken* filter fails open, so this is exactly the fire whose `last_error`
    must say the filter is broken. Both ride the same atomic commit."""
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow)

    created = await store.create_polled_run(
        ws,
        flow,
        trigger,
        specs=[_spec("poll:wf-f:0")],
        cursor={"baselined": True},
        seen_keys=["a", "b", "c"],
        sample={"item": {"id": "a"}},
        error="this trigger's filter couldn't be checked: boom",
        filtered_delta=2,
    )

    assert created is not None and len(created) == 1
    state = await _state(admin_engine, trigger)
    assert state["last_status"] == "ok"
    assert state["filtered_count"] == 2
    assert state["last_error"] == "this trigger's filter couldn't be checked: boom"


async def test_per_item_creates_one_run_each(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow)
    specs = [_spec("poll:wf-2:0"), _spec("poll:wf-2:1")]

    created = await store.create_polled_run(
        ws,
        flow,
        trigger,
        specs=specs,
        cursor={"baselined": True},
        seen_keys=["a", "b"],
        sample=None,
    )

    assert created is not None and len(created) == 2
    assert await _run_count(admin_engine, ws) == 2
    assert (await _state(admin_engine, trigger))["fired_count"] == 2


async def test_idempotent_per_fire(store: PostgresRunStore, admin_engine: AsyncEngine) -> None:
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow)
    spec = _spec("poll:wf-3:0")

    first = await store.create_polled_run(
        ws, flow, trigger, specs=[spec], cursor={"baselined": True}, seen_keys=["a"], sample=None
    )
    # A retry with the same spec (same idempotency key) hands back the original
    # run and does not advance the cursor a second time.
    second = await store.create_polled_run(
        ws,
        flow,
        trigger,
        specs=[spec],
        cursor={"baselined": True},
        seen_keys=["a", "b"],
        sample=None,
    )

    assert first is not None and second is not None
    assert second[0].run_id == first[0].run_id
    assert await _run_count(admin_engine, ws) == 1
    state = await _state(admin_engine, trigger)
    assert state["fired_count"] == 1  # advanced exactly once
    assert list(state["seen_keys"]) == ["a"]


async def test_poll_fire_runs_recovers_a_committed_fire(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow)
    specs = [_spec("poll:wf-4:0"), _spec("poll:wf-4:1")]
    await store.create_polled_run(
        ws, flow, trigger, specs=specs, cursor={"baselined": True}, seen_keys=[], sample=None
    )

    recovered = await store.poll_fire_runs(ws, idempotency_prefix="poll:wf-4:")
    assert {run.run_id for run in recovered} == {spec.run_id for spec in specs}
    # A different fire's prefix does not leak.
    assert await store.poll_fire_runs(ws, idempotency_prefix="poll:wf-other:") == []


async def test_poll_fire_runs_treats_prefix_metacharacters_literally(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    """Regression: a `_` in the prefix can never widen recovery to
    another fire's runs (exact `= ANY` key matching — a LIKE pattern would
    treat `_` as any-char)."""
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow)
    await store.create_polled_run(
        ws, flow, trigger, specs=[_spec("poll:wfXa:0")], cursor={}, seen_keys=[], sample=None
    )

    assert await store.poll_fire_runs(ws, idempotency_prefix="poll:wf_a:") == []
    assert len(await store.poll_fire_runs(ws, idempotency_prefix="poll:wfXa:")) == 1


async def test_skips_and_audits_at_concurrency_cap(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine, cap=1)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow)
    await _seed_live_run(admin_engine, ws, flow)  # fills the single slot

    result = await store.create_polled_run(
        ws, flow, trigger, specs=[_spec("poll:wf-5:0")], cursor={}, seen_keys=[], sample=None
    )

    assert result is None
    assert await _run_count(admin_engine, ws) == 1  # only the pre-seeded live run
    assert (await _state(admin_engine, trigger))["last_status"] == "skipped"
    skips = await _audit_actions(admin_engine, ws, "run.concurrency_skip")
    assert len(skips) == 1 and skips[0]["outcome"] == "denied"


async def test_skips_on_inactive_flow(store: PostgresRunStore, admin_engine: AsyncEngine) -> None:
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow)
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE flows SET is_active = false WHERE id = :id"), {"id": flow})

    result = await store.create_polled_run(
        ws, flow, trigger, specs=[_spec("poll:wf-6:0")], cursor={}, seen_keys=[], sample=None
    )
    assert result is None
    assert await _run_count(admin_engine, ws) == 0
    assert (await _state(admin_engine, trigger))["last_status"] == "skipped"


async def test_load_poll_trigger_and_record_state(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(
        admin_engine, ws, flow, config={"node_id": "poll", "url": "https://x.example.com"}
    )

    loaded = await store.load_poll_trigger(ws, trigger)
    assert loaded is not None
    assert loaded.enabled is True
    assert loaded.config["url"] == "https://x.example.com"
    assert loaded.cursor == {} and loaded.seen_keys == []
    assert await store.load_poll_trigger(ws, str(uuid.uuid4())) is None

    await store.record_trigger_state(
        ws, trigger, status="error", error="the endpoint could not be reached"
    )
    state = await _state(admin_engine, trigger)
    assert state["last_status"] == "error"


# -- Schedule-fire health via `create_triggered_run` -------------


async def test_scheduled_fire_records_health(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow, kind="schedule")

    created = await store.create_triggered_run(
        ws, flow, "schedule", idempotency_key="sched:wf-h1", trigger_id=trigger
    )
    assert created is not None
    state = await _state(admin_engine, trigger)
    assert state["last_status"] == "ok"
    assert state["fired_count"] == 1


async def test_replayed_scheduled_fire_counts_once(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    """`fired_count` counts fires, not activity attempts: the health write sits
    in the same nested block as the run INSERT, so a replay rolls it back with
    the duplicate."""
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow, kind="schedule")

    first = await store.create_triggered_run(
        ws, flow, "schedule", idempotency_key="sched:wf-h2", trigger_id=trigger
    )
    replay = await store.create_triggered_run(
        ws, flow, "schedule", idempotency_key="sched:wf-h2", trigger_id=trigger
    )
    assert first is not None and replay is not None
    assert first.run_id == replay.run_id
    assert (await _state(admin_engine, trigger))["fired_count"] == 1


async def test_scheduled_fire_at_the_cap_records_skipped(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    """The quota skip has no caller to answer with a 429 — `skipped` on
    the health row is the only place a tenant can see it happened."""
    ws = await _seed_workspace(admin_engine, cap=1)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow, kind="schedule")
    await _seed_live_run(admin_engine, ws, flow)

    created = await store.create_triggered_run(
        ws, flow, "schedule", idempotency_key="sched:wf-h3", trigger_id=trigger
    )
    assert created is None
    state = await _state(admin_engine, trigger)
    assert state["last_status"] == "skipped"
    assert state["fired_count"] == 0
    assert await _audit_actions(admin_engine, ws, "run.concurrency_skip")


async def test_fire_without_a_trigger_id_records_nothing(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    """Back-compat: a Schedule registered before trigger health carries no `trigger_id`.
    The fire still creates its run — it just records no health."""
    ws = await _seed_workspace(admin_engine)
    flow = await _seed_active_flow(admin_engine, ws)
    trigger = await _seed_poll_trigger(admin_engine, ws, flow, kind="schedule")

    created = await store.create_triggered_run(ws, flow, "schedule", idempotency_key="sched:wf-h4")
    assert created is not None
    state = await _state(admin_engine, trigger)
    assert state["last_status"] is None
    assert state["fired_count"] == 0

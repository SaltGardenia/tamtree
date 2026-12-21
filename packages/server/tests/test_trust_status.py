"""The guardrail rollup on the run row (`runs.trust_status`).

The rollup answers one question — *what did the trust layer do to this run?* —
and it has to answer it the same way from two tiers that write independently,
one of which legitimately writes after the run has already ended.

Worst wins, so the ladder's order is the contract: a redaction must not erase
a block that fired earlier in the same run, and a late escalation must be able
to raise a run that finished clean.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.guardrails import GuardrailEventRecord
from tamtree_server.guardrails.gateway import PgGuardrailGateway
from tamtree_server.guardrails.trust import (
    TRUST_STATUS_CLEAN,
    TRUST_STATUS_LADDER,
    trust_status_for_action,
)


def test_the_ladder_runs_from_nothing_happened_to_refused() -> None:
    assert TRUST_STATUS_LADDER == (
        "clean",
        "flagged",
        "redacted",
        "regenerated",
        "escalated",
        "blocked",
    )
    assert TRUST_STATUS_CLEAN == "clean"


@pytest.mark.parametrize(
    ("action", "status"),
    [
        ("flag", "flagged"),
        ("redact", "redacted"),
        ("regenerate", "regenerated"),
        ("retract_and_regenerate", "regenerated"),
        ("escalate_to_human", "escalated"),
        ("block", "blocked"),
    ],
)
def test_each_applied_action_maps_to_its_rung(action: str, status: str) -> None:
    assert trust_status_for_action(action) == status


def test_an_allow_raises_nothing() -> None:
    """A noted allow is still a run nothing was done to — the log records that
    a check had something to say, the rollup records what was done about it."""
    assert trust_status_for_action("allow") is None


def test_an_unknown_action_raises_nothing() -> None:
    """A writer ahead of this reader. Understating the rollup is recoverable
    (the decision log still has the row); inventing a rung is not."""
    assert trust_status_for_action("vaporize") is None


# -- the rollup, against the database -----------------------------------------


async def _seed_run(admin_engine: AsyncEngine, *, status: str = "running") -> tuple[str, str]:
    """A workspace with one run in it. Returns (workspace_id, run_id)."""
    workspace_id, flow_id, run_id = (str(uuid.uuid4()) for _ in range(3))
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'trust', :slug)"),
            {"id": workspace_id, "slug": f"trust-{workspace_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'trusted')"),
            {"id": flow_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 1, CAST(:status AS run_status), 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id, "status": status},
        )
    return workspace_id, run_id


async def _trust_status(admin_engine: AsyncEngine, run_id: str) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT trust_status FROM runs WHERE id = :id"), {"id": run_id}
                )
            ).scalar_one()
        )


def _record(
    workspace_id: str, run_id: str | None, action: str, **over: Any
) -> GuardrailEventRecord:
    fields: dict[str, Any] = {
        "workspace_id": workspace_id,
        "run_id": run_id,
        "step_id": "agent-1",
        "detector": "pii",
        "direction": "out",
        "tier": "inline",
        "action": action,
    }
    return GuardrailEventRecord(**(fields | over))


async def test_a_run_starts_clean_and_a_verdict_raises_it(admin_engine: AsyncEngine) -> None:
    workspace_id, run_id = await _seed_run(admin_engine)
    assert await _trust_status(admin_engine, run_id) == "clean"

    gateway = PgGuardrailGateway(admin_engine)
    await gateway.record_event(_record(workspace_id, run_id, "redact"))

    assert await _trust_status(admin_engine, run_id) == "redacted"


async def test_worst_wins_regardless_of_the_order_the_verdicts_arrive(
    admin_engine: AsyncEngine,
) -> None:
    """The rollup is a maximum, not a last-write-wins field: the block stands
    even though a milder verdict was recorded after it."""
    workspace_id, run_id = await _seed_run(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)

    await gateway.record_event(_record(workspace_id, run_id, "block"))
    await gateway.record_event(_record(workspace_id, run_id, "flag", detector="groundedness"))
    await gateway.record_event(_record(workspace_id, run_id, "redact"))

    assert await _trust_status(admin_engine, run_id) == "blocked"


async def test_a_later_worse_verdict_does_raise_it(admin_engine: AsyncEngine) -> None:
    workspace_id, run_id = await _seed_run(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)

    await gateway.record_event(_record(workspace_id, run_id, "flag"))
    assert await _trust_status(admin_engine, run_id) == "flagged"
    await gateway.record_event(_record(workspace_id, run_id, "escalate_to_human"))

    assert await _trust_status(admin_engine, run_id) == "escalated"


async def test_the_async_tier_can_still_raise_a_run_that_already_finished(
    admin_engine: AsyncEngine,
) -> None:
    """The async tier judges after the answer shipped, so its verdict
    lands on a terminal run. Refusing that write would silently drop exactly
    the verdicts a reviewer is looking for."""
    workspace_id, run_id = await _seed_run(admin_engine, status="succeeded")
    gateway = PgGuardrailGateway(admin_engine)

    await gateway.record_event(
        _record(workspace_id, run_id, "escalate_to_human", tier="async", detector="groundedness")
    )

    assert await _trust_status(admin_engine, run_id) == "escalated"
    # The run's own outcome is untouched — the two are different questions.
    async with admin_engine.begin() as conn:
        status = (
            await conn.execute(text("SELECT status FROM runs WHERE id = :id"), {"id": run_id})
        ).scalar_one()
    assert str(status) == "succeeded"


async def test_a_noted_allow_leaves_the_run_clean(admin_engine: AsyncEngine) -> None:
    workspace_id, run_id = await _seed_run(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)

    await gateway.record_event(_record(workspace_id, run_id, "allow", detail="looked at it"))

    assert await _trust_status(admin_engine, run_id) == "clean"


async def test_a_detector_error_is_operational_and_never_a_verdict(
    admin_engine: AsyncEngine,
) -> None:
    """A check that could not run enforced nothing. Reporting it as a verdict
    would tell a reviewer the platform acted when it did not — and the
    fail-open counter is where that failure is meant to surface."""
    workspace_id, run_id = await _seed_run(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)

    await gateway.record_event(
        _record(workspace_id, run_id, "allow", detector_error=True, tier="async")
    )

    assert await _trust_status(admin_engine, run_id) == "clean"


async def test_a_fail_closed_detector_error_raises_it_because_it_blocked(
    admin_engine: AsyncEngine,
) -> None:
    """The other half of the same rule: a fail-closed rule turns the error into
    a `block`, and a block is enforcement that really happened."""
    workspace_id, run_id = await _seed_run(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)

    await gateway.record_event(
        _record(workspace_id, run_id, "block", detector_error=True, tier="async")
    )

    assert await _trust_status(admin_engine, run_id) == "blocked"


async def test_a_verdict_with_no_run_rolls_up_nowhere(admin_engine: AsyncEngine) -> None:
    """The record's `run_id` is optional, and a decision outside a run has no
    run to describe. It must still be logged."""
    workspace_id, run_id = await _seed_run(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)

    await gateway.record_event(_record(workspace_id, None, "block", detector="standalone"))

    assert await _trust_status(admin_engine, run_id) == "clean"
    async with admin_engine.begin() as conn:
        logged = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM guardrail_events WHERE workspace_id = :ws"
                    " AND created_at >= now() - interval '1 hour'"
                ),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert logged == 1


async def test_the_rollup_writes_as_the_worker_role(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The tiers reach `record_event` on the worker's `tamtree_engine` login,
    under forced RLS. The ownership map gives that role INSERT-only on `guardrail_events`,
    so the UPDATE on `runs` is a different grant — held since 0002, and worth
    a test because a missing one would fail only in production."""
    workspace_id, run_id = await _seed_run(admin_engine)

    await PgGuardrailGateway(engine_role_engine).record_event(
        _record(workspace_id, run_id, "block")
    )

    assert await _trust_status(admin_engine, run_id) == "blocked"


async def test_the_rollup_cannot_reach_another_tenants_run(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """RLS is the backstop, not the run id: a record naming another
    workspace's run must not raise that run's status."""
    _, victim_run = await _seed_run(admin_engine)
    attacker_ws, _ = await _seed_run(admin_engine)

    await PgGuardrailGateway(engine_role_engine).record_event(
        _record(attacker_ws, victim_run, "block")
    )

    assert await _trust_status(admin_engine, victim_run) == "clean"

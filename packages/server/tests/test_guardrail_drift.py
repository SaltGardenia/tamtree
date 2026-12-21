"""The guardrail drift alert.

The signal is a *rate*: firings per run, per (detector, flow, flow_version),
over a window against the window before it. A raw count would trip on a busy
Monday; the question is whether the proportion of runs a check acts on has
moved.

The alert is edge-triggered for the same reason the is — an alert that
re-announces itself every tick is one an operator learns to ignore. These
tests pin both edges: the rise (audit row written once) and the fall (the
alert resolves, so a later re-trip is a new event).
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.models import GuardrailDriftTarget
from tamtree_server.guardrails.gateway import PgGuardrailGateway

WINDOW = 7


async def _seed_workspace(admin_engine: AsyncEngine) -> tuple[str, str]:
    workspace_id, flow_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'drift', :slug)"),
            {"id": workspace_id, "slug": f"drift-{workspace_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'Drifter')"),
            {"id": flow_id, "ws": workspace_id},
        )
    return workspace_id, flow_id


async def _seed_runs(
    admin_engine: AsyncEngine, workspace_id: str, flow_id: str, *, days_ago: float, count: int
) -> list[str]:
    run_ids = [str(uuid.uuid4()) for _ in range(count)]
    when = datetime.now(UTC) - timedelta(days=days_ago)
    async with admin_engine.begin() as conn:
        for run_id in run_ids:
            await conn.execute(
                text(
                    "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                    " trigger_type, created_at)"
                    " VALUES (:id, :ws, :flow, 1, 'succeeded', 'api', :when)"
                ),
                {"id": run_id, "ws": workspace_id, "flow": flow_id, "when": when},
            )
    return run_ids


async def _seed_firings(
    admin_engine: AsyncEngine,
    workspace_id: str,
    flow_id: str,
    *,
    days_ago: float,
    count: int,
    detector: str = "pii",
    action: str = "redact",
) -> None:
    when = datetime.now(UTC) - timedelta(days=days_ago)
    async with admin_engine.begin() as conn:
        for _ in range(count):
            await conn.execute(
                text(
                    "INSERT INTO guardrail_events (workspace_id, flow_id, flow_version, detector,"
                    " direction, tier, action, created_at)"
                    " VALUES (:ws, :flow, 1, :detector, 'out', 'inline', :action, :when)"
                ),
                {
                    "ws": workspace_id,
                    "flow": flow_id,
                    "detector": detector,
                    "action": action,
                    "when": when,
                },
            )


def _target(workspace_id: str, **over: Any) -> GuardrailDriftTarget:
    fields: dict[str, Any] = {
        "workspace_id": workspace_id,
        "window_days": WINDOW,
        "factor": 2.0,
        "min_events": 10,
    }
    return GuardrailDriftTarget(**(fields | over))


async def _alerts(admin_engine: AsyncEngine, workspace_id: str) -> list[Any]:
    async with admin_engine.begin() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT detector, active, rate, baseline_rate, events, runs,"
                        " first_alerted_at, resolved_at FROM guardrail_drift_alerts"
                        " WHERE workspace_id = :ws ORDER BY detector"
                    ),
                    {"ws": workspace_id},
                )
            ).all()
        )


async def _audit_rows(admin_engine: AsyncEngine, workspace_id: str) -> list[Any]:
    async with admin_engine.begin() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT action, target_id, metadata FROM audit_log"
                        " WHERE workspace_id = :ws AND action = 'guardrail.drift_alert'"
                        " ORDER BY created_at"
                    ),
                    {"ws": workspace_id},
                )
            ).all()
        )


async def _drifting(admin_engine: AsyncEngine) -> tuple[str, str]:
    """A workspace whose `pii` firing rate has doubled: 20 runs in each window,
    2 firings then 20."""
    workspace_id, flow_id = await _seed_workspace(admin_engine)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=10, count=20)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=2, count=20)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=10, count=2)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=2, count=20)
    return workspace_id, flow_id


async def test_a_doubled_firing_rate_trips_the_alert(admin_engine: AsyncEngine) -> None:
    workspace_id, flow_id = await _drifting(admin_engine)

    rising = await PgGuardrailGateway(admin_engine).detect_drift(_target(workspace_id))

    assert rising == [f"pii:{flow_id}:1"]
    (alert,) = await _alerts(admin_engine, workspace_id)
    assert alert.active is True
    assert alert.rate == 1.0  # 20 firings / 20 runs
    assert alert.baseline_rate == 0.1  # 2 firings / 20 runs
    assert (alert.events, alert.runs) == (20, 20)


async def test_the_alert_is_edge_triggered(admin_engine: AsyncEngine) -> None:
    """A second pass over the same data is the same alert continuing: the row
    is refreshed, the audit log is not re-written, and the tick reports nothing
    new to tell anyone about."""
    workspace_id, _ = await _drifting(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)

    first = await gateway.detect_drift(_target(workspace_id))
    second = await gateway.detect_drift(_target(workspace_id))

    assert len(first) == 1 and second == []
    assert len(await _audit_rows(admin_engine, workspace_id)) == 1


async def test_the_audit_row_says_why_it_tripped(admin_engine: AsyncEngine) -> None:
    """An alert a reviewer cannot check is an alert they have to trust. The
    metadata carries both rates, the threshold and the counts behind them."""
    workspace_id, flow_id = await _drifting(admin_engine)

    await PgGuardrailGateway(admin_engine).detect_drift(_target(workspace_id))

    (row,) = await _audit_rows(admin_engine, workspace_id)
    assert row.target_id == flow_id
    metadata = row.metadata if isinstance(row.metadata, dict) else {}
    assert metadata["detector"] == "pii"
    assert metadata["flow_version"] == 1
    assert metadata["rate"] == 1.0
    assert metadata["baseline_rate"] == 0.1
    assert metadata["factor"] == 2.0
    assert (metadata["events"], metadata["runs"]) == (20, 20)


async def test_the_floor_suppresses_a_quiet_flow(admin_engine: AsyncEngine) -> None:
    """Three firings where there was one is a tripled rate and means nothing.
    The floor is what separates a signal from arithmetic."""
    workspace_id, flow_id = await _seed_workspace(admin_engine)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=10, count=20)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=2, count=20)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=10, count=1)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=2, count=3)

    assert await PgGuardrailGateway(admin_engine).detect_drift(_target(workspace_id)) == []
    assert await _alerts(admin_engine, workspace_id) == []


async def test_a_steady_rate_does_not_trip(admin_engine: AsyncEngine) -> None:
    """Twice the traffic at the same rate is not drift — which is the whole
    reason the measure is per run rather than a count."""
    workspace_id, flow_id = await _seed_workspace(admin_engine)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=10, count=20)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=2, count=40)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=10, count=10)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=2, count=20)

    assert await PgGuardrailGateway(admin_engine).detect_drift(_target(workspace_id)) == []


async def test_a_new_flow_version_with_no_baseline_never_alerts(
    admin_engine: AsyncEngine,
) -> None:
    """A version that did not exist a window ago cannot have drifted. Without
    this guard every busy first week would read as a regression."""
    workspace_id, flow_id = await _seed_workspace(admin_engine)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=2, count=30)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=2, count=30)

    assert await PgGuardrailGateway(admin_engine).detect_drift(_target(workspace_id)) == []


async def test_a_check_that_never_fired_here_before_trips(admin_engine: AsyncEngine) -> None:
    """The baseline is zero, so no factor can be computed from it — and a
    detector that suddenly fires on a fifth of a flow's runs is the clearest
    drift there is."""
    workspace_id, flow_id = await _seed_workspace(admin_engine)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=10, count=50)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=2, count=50)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=2, count=12)

    rising = await PgGuardrailGateway(admin_engine).detect_drift(_target(workspace_id))

    assert rising == [f"pii:{flow_id}:1"]
    (alert,) = await _alerts(admin_engine, workspace_id)
    assert alert.baseline_rate == 0.0


async def test_an_alert_resolves_when_the_rate_comes_back_down(
    admin_engine: AsyncEngine,
) -> None:
    """The alert describes now, not history: once the elevated week has aged
    out of the window the row is resolved, which is also what makes a later
    re-trip a new edge rather than a silent continuation."""
    workspace_id, flow_id = await _drifting(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)
    await gateway.detect_drift(_target(workspace_id))

    # The next tick sees a matched pair of windows: nothing has moved.
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=10, count=18)

    assert await gateway.detect_drift(_target(workspace_id)) == []
    (alert,) = await _alerts(admin_engine, workspace_id)
    assert alert.active is False
    assert alert.resolved_at is not None


async def test_a_resolved_alert_that_trips_again_is_a_new_edge(
    admin_engine: AsyncEngine,
) -> None:
    workspace_id, flow_id = await _drifting(admin_engine)
    gateway = PgGuardrailGateway(admin_engine)
    await gateway.detect_drift(_target(workspace_id))
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=10, count=18)
    await gateway.detect_drift(_target(workspace_id))  # resolves

    # ...and the rate climbs again.
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=1, count=40)
    rising = await gateway.detect_drift(_target(workspace_id))

    assert rising == [f"pii:{flow_id}:1"]
    assert len(await _audit_rows(admin_engine, workspace_id)) == 2
    (alert,) = await _alerts(admin_engine, workspace_id)
    assert alert.active is True and alert.resolved_at is None


async def test_unattributed_firings_are_not_a_flow_alert(admin_engine: AsyncEngine) -> None:
    """A verdict with no flow (which is allowed) has no flow to name in an
    alert, so it is counted nowhere rather than attributed somewhere."""
    workspace_id, flow_id = await _seed_workspace(admin_engine)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=10, count=20)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=2, count=20)
    async with admin_engine.begin() as conn:
        for days_ago, count in ((10.0, 2), (2.0, 30)):
            for _ in range(count):
                await conn.execute(
                    text(
                        "INSERT INTO guardrail_events (workspace_id, detector, direction,"
                        " tier, action, created_at)"
                        " VALUES (:ws, 'pii', 'out', 'inline', 'redact', :when)"
                    ),
                    {"ws": workspace_id, "when": datetime.now(UTC) - timedelta(days=days_ago)},
                )

    assert await PgGuardrailGateway(admin_engine).detect_drift(_target(workspace_id)) == []


async def test_a_noted_allow_is_not_a_firing(admin_engine: AsyncEngine) -> None:
    """The alert uses the feed's own definition of significant, so the two can
    never disagree about what happened: an `allow` did nothing."""
    workspace_id, flow_id = await _seed_workspace(admin_engine)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=10, count=20)
    await _seed_runs(admin_engine, workspace_id, flow_id, days_ago=2, count=20)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=10, count=2)
    await _seed_firings(admin_engine, workspace_id, flow_id, days_ago=2, count=30, action="allow")

    assert await PgGuardrailGateway(admin_engine).detect_drift(_target(workspace_id)) == []


async def test_the_tick_visits_only_workspaces_with_attributed_traffic(
    admin_engine: AsyncEngine,
) -> None:
    """The target list is the tick's one cross-tenant read; a workspace with no
    firings has no rate to compare and is not visited at all."""
    busy, _ = await _drifting(admin_engine)
    quiet, _ = await _seed_workspace(admin_engine)

    targets = await PgGuardrailGateway(admin_engine).drift_targets()

    ids = {target.workspace_id for target in targets}
    assert busy in ids
    assert quiet not in ids


async def test_the_thresholds_come_off_the_workspace_settings(
    admin_engine: AsyncEngine,
) -> None:
    """A workspace that has tuned its thresholds gets them; one that has not
    gets the documented defaults, not nulls."""
    tuned, _ = await _drifting(admin_engine)
    default, _ = await _drifting(admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE workspaces SET settings = settings"
                ' || \'{"guardrail_drift_window_days": 14,'
                '     "guardrail_drift_factor": 3.5,'
                '     "guardrail_drift_min_events": 25}\'::jsonb'
                " WHERE id = :id"
            ),
            {"id": tuned},
        )

    targets = {t.workspace_id: t for t in await PgGuardrailGateway(admin_engine).drift_targets()}

    assert (targets[tuned].window_days, targets[tuned].factor, targets[tuned].min_events) == (
        14,
        3.5,
        25,
    )
    assert (
        targets[default].window_days,
        targets[default].factor,
        targets[default].min_events,
    ) == (7, 2.0, 10)


async def test_the_pass_writes_as_the_worker_role(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The tick runs on the worker's `tamtree_engine` login under forced RLS —
    the alert upsert, the audit row and the two aggregate reads all have to
    work there, and a missing grant would fail only in production."""
    workspace_id, flow_id = await _drifting(admin_engine)

    rising = await PgGuardrailGateway(engine_role_engine).detect_drift(_target(workspace_id))

    assert rising == [f"pii:{flow_id}:1"]
    assert len(await _audit_rows(admin_engine, workspace_id)) == 1


async def test_one_workspaces_traffic_never_moves_anothers_alert(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    workspace_id, _ = await _drifting(admin_engine)
    other, _ = await _drifting(admin_engine)

    await PgGuardrailGateway(engine_role_engine).detect_drift(_target(workspace_id))

    assert len(await _alerts(admin_engine, workspace_id)) == 1
    assert await _alerts(admin_engine, other) == []

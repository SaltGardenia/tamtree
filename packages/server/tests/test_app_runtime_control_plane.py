"""The lift condition and the per-workspace resolver (batch 3).

Two questions, one row: *may this workspace run code* (admission) and *where*
(dispatch). Both are answered from `workspace_runtimes`, and both must answer
"no" in every state that is not exactly `ready` — because the alternative to a
refusal here is not a slower step, it is tenant code on a boundary the control
plane already decided was too weak for it.

The negative cases carry the weight. A lift that is too generous is invisible
until it is an incident, so each one asserts the specific state that must not
lift, not merely that something refused.
"""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.apps.runtime import (
    APP_RUNTIME_FEATURE,
    PostgresEndpointResolver,
    evaluate_lift,
    isolation_shortfall,
    load_runtime,
    posture_mismatch,
    runtime_refusal,
)

FLOOR: dict[str, Any] = {
    "runtime_class": "gvisor",
    "network_policy_enforced": True,
    "seccomp_enforced": True,
    "read_only_root_fs": True,
}

#: What a pod installed with no `runtimeClass` reports — the single-tenant
#: cluster shape an operator declares with `TAMTREE_APP_RUNTIME_RUNTIME_CLASS=""`.
#: Everything else about it is exactly the floor.
NO_KERNEL_BOUNDARY: dict[str, Any] = {**FLOOR, "runtime_class": ""}


class Gate:
    """An `EntitlementGate` that answers from a set, like a SaaS control plane's
    would. The core default allows everything, which is why the interesting tests
    are the ones that do not."""

    def __init__(self, *features: str) -> None:
        self._features = set(features)

    async def check(self, workspace_id: str, feature: str) -> bool:
        return feature in self._features


async def _workspace(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _seed_runtime(engine: AsyncEngine, workspace_id: str, **columns: Any) -> None:
    values: dict[str, Any] = {
        "status": "ready",
        "endpoint": "dns:///runtime.tenants:8443",
        "contract_version": 1,
        "isolation": FLOOR,
        **columns,
    }
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_runtimes"
                " (workspace_id, status, endpoint, contract_version, isolation)"
                " VALUES (:ws, :status, :endpoint, :contract_version, CAST(:isolation AS jsonb))"
                " ON CONFLICT (workspace_id) DO UPDATE SET"
                "  status = EXCLUDED.status, endpoint = EXCLUDED.endpoint,"
                "  contract_version = EXCLUDED.contract_version, isolation = EXCLUDED.isolation"
            ),
            {"ws": workspace_id, **values, "isolation": json.dumps(values["isolation"])},
        )


# --- The isolation floor (condition c) ---------------------------------


def test_the_floor_is_met_by_a_complete_report() -> None:
    assert isolation_shortfall(FLOOR) is None


@pytest.mark.parametrize(
    "missing",
    ["runtime_class", "network_policy_enforced", "seccomp_enforced", "read_only_root_fs"],
)
def test_every_element_of_the_floor_is_load_bearing(missing: str) -> None:
    """Each element on its own is enough to refuse. Written as a sweep because
    the failure mode is someone relaxing one of them and nothing noticing."""
    report = dict(FLOOR)
    report[missing] = "" if missing == "runtime_class" else False
    assert isolation_shortfall(report) is not None


def test_a_pod_on_the_default_runtime_class_is_not_a_boundary() -> None:
    """The real-world shape of this failure: a cluster with no gVisor
    RuntimeClass installed schedules the pod on the default one and everything
    else looks healthy."""
    report = dict(FLOOR) | {"runtime_class": "runc"}
    assert "kernel-isolating" in (isolation_shortfall(report) or "")


def test_no_report_at_all_is_a_refusal_not_a_pass() -> None:
    assert isolation_shortfall(None) is not None
    assert isolation_shortfall({}) is not None


# --- the row's own conditions (b) ---------------------------------------------


def test_no_runtime_is_a_refusal() -> None:
    assert runtime_refusal(None, contract_major=1) is not None


@pytest.mark.parametrize(
    "status", ["requested", "provisioning", "sleeping", "unhealthy", "deprovisioning", "failed"]
)
async def test_only_ready_takes_work(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, status: str
) -> None:
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, status=status)
    async with app_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        runtime = await load_runtime(conn, ws)
    assert runtime is not None
    assert runtime_refusal(runtime, contract_major=1) is not None


async def test_an_unknown_contract_major_is_refused_before_a_channel_is_opened(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """The client refuses this on the wire too. Refusing it here as well means a
    workspace whose runtime was rolled to a newer contract stops being admitted
    rather than failing one step at a time."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, contract_version=2)
    resolver = PostgresEndpointResolver(app_engine, contract_major=1)
    assert await resolver.resolve(ws) is None


# --- the resolver -------------------------------------------------------------


async def test_a_ready_runtime_resolves_to_its_endpoint(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws)
    endpoint = await PostgresEndpointResolver(app_engine).resolve(ws)
    assert endpoint is not None
    assert endpoint.target == "dns:///runtime.tenants:8443"


async def test_a_workspace_with_no_runtime_resolves_to_nothing(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """`None`, which the driver turns into a failed step — never a fallback to a
    weaker driver, which is the one outcome never permits."""
    ws = await _workspace(admin_engine)
    assert await PostgresEndpointResolver(app_engine).resolve(ws) is None


async def test_one_workspaces_runtime_is_not_anothers(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """The whole reason the static resolver is refused on hosted: the answer is
    per workspace, and RLS is what makes that true rather than a WHERE clause."""
    tenant, neighbour = await _workspace(admin_engine), await _workspace(admin_engine)
    await _seed_runtime(app_engine, tenant)
    resolver = PostgresEndpointResolver(app_engine)
    assert await resolver.resolve(tenant) is not None
    assert await resolver.resolve(neighbour) is None


# --- the lift (all three conditions) ------------------------------------------


async def test_the_lift_needs_the_entitlement(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws)
    decision = await evaluate_lift(app_engine, Gate(), ws)
    assert decision.lifted is False
    assert decision.entitled is False
    assert "plan" in (decision.reason or "")


async def test_the_entitlement_alone_does_not_lift(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """The accept criterion, verbatim: `app_runtime` on but no healthy
    runtime is still a refusal."""
    ws = await _workspace(admin_engine)
    decision = await evaluate_lift(app_engine, Gate("app_runtime"), ws)
    assert decision.lifted is False
    assert decision.entitled is True
    assert decision.status is None


async def test_entitlement_plus_a_healthy_runtime_lifts(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws)
    decision = await evaluate_lift(app_engine, Gate("app_runtime"), ws)
    assert decision.lifted is True
    assert decision.reason is None
    assert decision.status == "ready"


async def test_a_runtime_going_unhealthy_takes_the_lift_back(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """Nothing is cached, so this is the next admission, not the next deploy."""
    ws = await _workspace(admin_engine)
    gate = Gate("app_runtime")
    await _seed_runtime(app_engine, ws)
    assert (await evaluate_lift(app_engine, gate, ws)).lifted is True
    await _seed_runtime(app_engine, ws, status="unhealthy")
    assert (await evaluate_lift(app_engine, gate, ws)).lifted is False


async def test_a_runtime_below_the_isolation_floor_does_not_lift(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, isolation=dict(FLOOR) | {"runtime_class": "runc"})
    decision = await evaluate_lift(app_engine, Gate("app_runtime"), ws)
    assert decision.lifted is False
    assert decision.status == "ready"  # serving, and still not admissible


# --- scale-to-zero on the two paths that read the row -----------------


async def test_an_idle_workspace_does_not_lose_code_node_for_being_idle(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """The correction scale-to-zero forced. Admission asks whether a workspace
    *may* run code, and a sleeping runtime may: it exists, it met the floor when
    it last served, and a dispatch brings it back. Refusing here would make the
    entitlement flicker with traffic — a publish screen that says "no code
    nodes" because nobody ran anything for five minutes."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, status="sleeping")
    decision = await evaluate_lift(app_engine, Gate(APP_RUNTIME_FEATURE), ws)
    assert decision.lifted is True


async def test_a_sleeping_runtime_a_dispatch_cannot_wake_still_refuses(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """Self-host, or a control plane that provisions nothing: there is no way to
    bring the pod back, so the step fails with a reason rather than dialing an
    address where nothing is listening."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, status="sleeping")
    assert await PostgresEndpointResolver(app_engine).resolve(ws) is None


async def test_a_dispatch_wakes_a_sleeping_runtime_before_returning_its_address(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """Synchronous on the dispatch path on purpose: refusing the step and asking
    the user to try again once their runtime is up would turn a cost
    optimisation nobody asked for into a visible failure.

    The row is marked `waking` *before* the wake, so a second dispatch arriving
    behind this one sees one in progress rather than starting another."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, status="sleeping")
    woke: list[tuple[str, str]] = []
    seen_status: list[str] = []

    async def waker(workspace_id: str, endpoint: str) -> bool:
        woke.append((workspace_id, endpoint))
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            runtime = await load_runtime(conn, workspace_id)
        seen_status.append(runtime.status if runtime else "gone")
        return True

    endpoint = await PostgresEndpointResolver(app_engine, waker=waker).resolve(ws)

    assert endpoint is not None
    assert woke == [(ws, "dns:///runtime.tenants:8443")]
    assert seen_status == ["waking"]


async def test_a_wake_that_does_not_land_resolves_to_nothing(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """No fallback here either: a runtime that would not come back is a failed
    step, not a reason to run the code somewhere weaker."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, status="sleeping")

    async def waker(workspace_id: str, endpoint: str) -> bool:
        return False

    assert await PostgresEndpointResolver(app_engine, waker=waker).resolve(ws) is None


async def test_dispatch_records_that_the_runtime_was_wanted(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """`last_used_at` is how the reconciler tells an idle runtime from a busy
    one, so the thing that uses it is the thing that stamps it."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws)
    assert await PostgresEndpointResolver(app_engine).resolve(ws) is not None
    async with app_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        runtime = await load_runtime(conn, ws)
    assert runtime is not None and runtime.last_used_at is not None


async def test_a_busy_workspace_is_not_stamped_on_every_step(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """The column is compared against `idle_gc_seconds`, which is measured in
    minutes. Stamping every step would put a write on the hot path of every Code
    node in the product for no extra truth."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws)
    resolver = PostgresEndpointResolver(app_engine)
    await resolver.resolve(ws)
    async with app_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        first = (await load_runtime(conn, ws)).last_used_at  # type: ignore[union-attr]
    await resolver.resolve(ws)
    async with app_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        second = (await load_runtime(conn, ws)).last_used_at  # type: ignore[union-attr]
    assert first == second


# --- the floor is an entitlement condition, not a health condition -------------


def test_a_pod_installed_without_a_runtime_class_matches_what_was_asked() -> None:
    """The distinction the whole option turns on: this pod is *not* broken. It
    is the pod a single-tenant deployment asked for, and it is below the floor.
    """
    assert posture_mismatch(NO_KERNEL_BOUNDARY, expected_runtime_class="") is None
    assert isolation_shortfall(NO_KERNEL_BOUNDARY) is not None


def test_a_pod_that_lost_the_boundary_it_was_installed_with_is_unhealthy() -> None:
    """The case the health check exists for: the deployment asked for gVisor and
    the cluster gave it the host kernel. Nobody chose that, so it is a fault."""
    mismatch = posture_mismatch(NO_KERNEL_BOUNDARY, expected_runtime_class="gvisor")
    assert mismatch is not None
    assert "gvisor" in mismatch


def test_a_pod_matching_a_gvisor_deployment_is_both_healthy_and_entitled() -> None:
    assert posture_mismatch(FLOOR, expected_runtime_class="gvisor") is None
    assert isolation_shortfall(FLOOR) is None


@pytest.mark.parametrize(
    "missing", ["network_policy_enforced", "seccomp_enforced", "read_only_root_fs"]
)
def test_the_unoverridable_elements_are_still_health_failures(missing: str) -> None:
    """Only the runtimeClass is an operator's declaration. A pod reporting no
    seccomp profile is a fault on any deployment, because no setting asked for
    one."""
    report = {**NO_KERNEL_BOUNDARY, missing: False}
    assert posture_mismatch(report, expected_runtime_class="") is not None


def test_no_report_at_all_is_a_mismatch_whatever_was_asked() -> None:
    assert posture_mismatch(None, expected_runtime_class="") is not None
    assert posture_mismatch({}, expected_runtime_class="gvisor") is not None


# --- what the floor gates, and what it does not -------------------------------


async def test_a_below_floor_runtime_refuses_a_code_step(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, isolation=NO_KERNEL_BOUNDARY)
    assert await PostgresEndpointResolver(app_engine).resolve(ws, kind="code") is None


async def test_a_below_floor_runtime_still_takes_an_app_step(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """An App is admin-deployed into a pod installed from the same setting as
    this runtime, so it cannot have a weaker posture than the pod refusing the
    Code step beside it — and the same deployment runs Code on the host kernel
    through `SubprocessToolRuntime` already."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, isolation=NO_KERNEL_BOUNDARY)
    endpoint = await PostgresEndpointResolver(app_engine).resolve(ws, kind="app")
    assert endpoint is not None
    assert endpoint.target == "dns:///runtime.tenants:8443"


async def test_the_kind_exemption_is_the_floor_and_nothing_else(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """An App is exempt from the *floor*, never from the row, the status or the
    contract major — a runtime that cannot take work cannot take an App either.
    """
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, status="unhealthy", isolation=NO_KERNEL_BOUNDARY)
    assert await PostgresEndpointResolver(app_engine).resolve(ws, kind="app") is None
    await _seed_runtime(app_engine, ws, contract_version=99, isolation=NO_KERNEL_BOUNDARY)
    assert await PostgresEndpointResolver(app_engine).resolve(ws, kind="app") is None


async def test_a_below_floor_runtime_is_never_lifted(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """The compensating refusal, and the reason emptying the setting is not a
    quiet weakening: the App Runtime admin screen shows every workspace's
    runtime as not lifted, with the reason naming why. (Code steps no longer
    depend on this: they run in the built-in executor.)"""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, isolation=NO_KERNEL_BOUNDARY)
    lift = await evaluate_lift(app_engine, Gate(APP_RUNTIME_FEATURE), ws)
    assert lift.lifted is False
    assert lift.reason is not None
    assert "runtimeClass" in lift.reason
    # …and the runtime is `ready` while it refuses: healthy, not entitled.
    assert lift.status == "ready"


async def test_code_is_the_default_question_asked_of_the_resolver(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """A caller that says nothing gets the strict answer. The exemption has to
    be asked for by name."""
    ws = await _workspace(admin_engine)
    await _seed_runtime(app_engine, ws, isolation=NO_KERNEL_BOUNDARY)
    assert await PostgresEndpointResolver(app_engine).resolve(ws) is None

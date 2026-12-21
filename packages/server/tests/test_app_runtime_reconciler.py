"""The reconciler: the state machine that makes `workspace_runtimes` true.

Before this existed a row reached `ready` because someone typed it. These tests
exist to make sure it now reaches `ready` for exactly one reason — a pod
answered a health check and what it said met the floor — and that every other
outcome moves the row *away* from `ready`, since that is the direction in which
being wrong costs a refusal rather than an escape.

Everything runs against a real Postgres. The reconcile tests connect as
**`tamtree_engine`**, the role the worker actually uses, so the column-scoped
grants from the two migrations are part of what is under test: a write the
reconciler is not entitled to make fails here rather than in production.
"""

import json
import shlex
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.apps.runtime import evaluate_lift, load_runtime
from tamtree_server.apps.runtime_egress import build_egress_gateway_reconciler
from tamtree_server.apps.runtime_reconciler import (
    MTLS_SECRET_KEYS,
    HelmRuntimeProvisioner,
    KubectlSecretInspector,
    PgWorkspaceRuntimeReconciler,
    RuntimeObservation,
    RuntimePlan,
    RuntimeWaker,
    SecretObservation,
    build_workspace_runtime_reconciler,
    build_workspace_runtime_waker,
    runtime_endpoint,
    secret_shortfall,
)
from tamtree_server.platform.settings import Settings

FLOOR: dict[str, Any] = {
    "runtime_class": "gvisor",
    "network_policy_enforced": True,
    "seccomp_enforced": True,
    "read_only_root_fs": True,
}


class FakeProvisioner:
    """A cluster that does what it is told, and remembers being told."""

    def __init__(self, *, fails: int = 0) -> None:
        self.applied: list[RuntimePlan] = []
        self.removed: list[str] = []
        self.scaled: list[bool] = []
        self._fails = fails

    async def scale(self, workspace_id: str, *, namespace: str, awake: bool) -> None:
        self._maybe_fail()
        self.scaled.append(awake)

    async def ensure(self, plan: RuntimePlan) -> None:
        self._maybe_fail()
        self.applied.append(plan)

    def _maybe_fail(self) -> None:
        """`fails=n` makes the next n helm calls raise, the way a real one does
        when the cluster refuses — shared by both verbs, because a cluster that
        will not take an apply will not take a scale either."""
        if self._fails:
            self._fails -= 1
            raise RuntimeError("helm upgrade failed: timed out waiting for the condition")

    async def remove(self, workspace_id: str, *, namespace: str) -> None:
        self.removed.append(workspace_id)


class FakeProbe:
    """A pod that answers however the test needs it to, one answer per call."""

    def __init__(self, *answers: RuntimeObservation | Exception) -> None:
        self._answers = list(answers)
        self.dialed: list[str] = []

    async def probe(self, endpoint: str) -> RuntimeObservation:
        self.dialed.append(endpoint)
        answer = self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def healthy(**overrides: Any) -> RuntimeObservation:
    """A pod answering the way a healthy one does, with whatever this test needs
    changed. Defaults go under the overrides, not beside them, so asking for a
    different contract major is an override rather than a duplicate argument."""
    fields: dict[str, Any] = {
        "serving": True,
        "contract_version": 1,
        "agent_version": "0.1.0",
        **overrides,
    }
    fields["isolation"] = {**FLOOR, **overrides.get("isolation", {})}
    return RuntimeObservation(**fields)


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "TAMTREE_APP_RUNTIME_NAMESPACE": "tamtree-runtimes",
        "TAMTREE_APP_RUNTIME_HEALTH_INTERVAL_S": "60",
        "TAMTREE_APP_RUNTIME_PROVISION_TIMEOUT_S": "600",
        **overrides,
    }
    return Settings(**values)


async def _workspace(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _seed(engine: AsyncEngine, workspace_id: str, **columns: Any) -> None:
    values: dict[str, Any] = {
        "status": "requested",
        "status_since": datetime.now(UTC),
        "endpoint": None,
        "contract_version": None,
        "isolation": None,
        "image_digest": None,
        "last_health_at": None,
        "last_used_at": None,
        "idle_gc_seconds": 300,
        "release_channel": "stable",
        **columns,
    }
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_runtimes (workspace_id, status, status_since, endpoint,"
                " contract_version, isolation, image_digest, last_health_at, last_used_at,"
                " idle_gc_seconds, release_channel)"
                " VALUES (:ws, :status, :status_since, :endpoint, :contract_version,"
                " CAST(:isolation AS jsonb), :image_digest, :last_health_at, :last_used_at,"
                " :idle_gc_seconds, :release_channel)"
            ),
            {
                "ws": workspace_id,
                **values,
                "isolation": json.dumps(values["isolation"]) if values["isolation"] else None,
            },
        )


async def _row(engine: AsyncEngine, workspace_id: str) -> Any:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        return await load_runtime(conn, workspace_id)


def _reconciler(
    engine: AsyncEngine,
    *,
    provisioner: FakeProvisioner | None = None,
    probe: FakeProbe | None = None,
    secrets: Any | None = None,
    **setting_overrides: Any,
) -> PgWorkspaceRuntimeReconciler:
    return PgWorkspaceRuntimeReconciler(
        engine,
        settings=settings(**setting_overrides),
        provisioner=provisioner,
        probe=probe or FakeProbe(healthy()),
        secrets=secrets,
    )


# --- the endpoint -------------------------------------------------------------


def test_the_endpoint_is_derived_not_discovered() -> None:
    """The release name, the Service name and the endpoint all come from the
    workspace id, so a row and its cluster objects cannot drift apart. `dns:///`
    because gRPC re-resolves it: a rolled pod keeps the Service and changes its
    address."""
    endpoint = runtime_endpoint("ws-1", namespace="tamtree-runtimes")
    assert endpoint == "dns:///tamtree-rt-ws-1.tamtree-runtimes.svc.cluster.local:50051"


# --- the sweep ----------------------------------------------------------------


async def test_the_sweep_finds_every_runtime_that_is_not_ready(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws_requested = await _workspace(admin_engine)
    ws_unhealthy = await _workspace(admin_engine)
    await _seed(admin_engine, ws_requested, status="requested")
    await _seed(admin_engine, ws_unhealthy, status="unhealthy")

    found = await _reconciler(engine_role_engine).scan(limit=50)
    assert set(found) >= {ws_requested, ws_unhealthy}


async def test_a_ready_runtime_is_re_probed_once_its_report_ages_out(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The security-relevant half of the scan. Admission reads the *stored*
    isolation report, so a runtime that stops meeting the floor keeps admitting
    work until this picks it up — which is why the interval is a parameter and
    not a polling preference."""
    fresh = await _workspace(admin_engine)
    stale = await _workspace(admin_engine)
    now = datetime.now(UTC)
    await _seed(admin_engine, fresh, status="ready", last_health_at=now)
    await _seed(admin_engine, stale, status="ready", last_health_at=now - timedelta(minutes=30))

    found = await _reconciler(engine_role_engine).scan(limit=50)
    assert stale in found
    assert fresh not in found


async def test_the_sweep_leaves_terminal_and_sleeping_runtimes_alone(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`failed` is terminal by design — retrying it forever would turn an alert
    into background noise — and `sleeping` belongs to scale-to-zero, which does
    not exist yet. Both would otherwise be swept every minute for nothing."""
    failed = await _workspace(admin_engine)
    sleeping = await _workspace(admin_engine)
    await _seed(admin_engine, failed, status="failed")
    await _seed(admin_engine, sleeping, status="sleeping")

    found = await _reconciler(engine_role_engine).scan(limit=50)
    assert failed not in found
    assert sleeping not in found


async def test_the_stalest_runtime_is_reconciled_first(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """A capped tick must not starve the runtime nobody has heard from: with a
    limit of one, the one waiting longest is the one that gets the tick."""
    recent = await _workspace(admin_engine)
    ancient = await _workspace(admin_engine)
    now = datetime.now(UTC)
    await _seed(admin_engine, recent, status="unhealthy", last_health_at=now - timedelta(minutes=2))
    await _seed(admin_engine, ancient, status="unhealthy", last_health_at=now - timedelta(days=1))

    found = await _reconciler(engine_role_engine).scan(limit=1)
    assert found == [ancient]


# --- converging one runtime ---------------------------------------------------


async def test_a_requested_runtime_is_installed_probed_and_marked_ready(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The happy path, end to end in one tick: the chart is installed with this
    workspace's own limits, the pod is dialed, and what it said about itself is
    written down for admission to read."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="requested")
    provisioner, probe = FakeProvisioner(), FakeProbe(healthy())

    result = await _reconciler(engine_role_engine, provisioner=provisioner, probe=probe).reconcile(
        ws
    )

    assert (result.status, result.changed) == ("ready", True)
    assert [plan.workspace_id for plan in provisioner.applied] == [ws]
    assert provisioner.applied[0].cpu_millis == 1000  # Default, from the row
    row = await _row(engine_role_engine, ws)
    assert row.status == "ready"
    assert row.endpoint == runtime_endpoint(ws, namespace="tamtree-runtimes")
    assert row.contract_version == 1
    assert row.isolation == FLOOR
    assert row.last_health_at is not None


async def test_a_ready_runtime_lifts_the_isolation_floor_for_its_workspace(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The point of the whole batch: nothing else in the product changes, and
    the workspace may now run code — because a pod answered, not because a row
    was edited."""

    class Gate:
        async def check(self, workspace_id: str, feature: str) -> bool:
            return True

    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="requested")
    assert (await evaluate_lift(engine_role_engine, Gate(), ws)).lifted is False

    await _reconciler(engine_role_engine, provisioner=FakeProvisioner()).reconcile(ws)

    assert (await evaluate_lift(engine_role_engine, Gate(), ws)).lifted is True


async def test_a_steady_runtime_is_probed_but_not_re_applied(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Re-applying every chart every health interval would make the cadence a
    load on the API server rather than on this worker. Steady state is one dial
    per runtime per tick and nothing else."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="ready", endpoint="dns:///rt:50051", image_digest="sha:a")
    provisioner, probe = FakeProvisioner(), FakeProbe(healthy())

    result = await _reconciler(engine_role_engine, provisioner=provisioner, probe=probe).reconcile(
        ws
    )

    assert (result.status, result.changed) == ("ready", False)
    assert provisioner.applied == []
    assert probe.dialed == ["dns:///rt:50051"]


async def test_a_new_image_digest_rolls_the_pod(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """ "Was the escape fix rolled out to this tenant" has an answer only
    if a digest change actually reaches the pod. The row's recorded digest not
    matching the deployment's desired one is what triggers the apply."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine, ws, status="ready", endpoint="dns:///rt:50051", image_digest="sha:old"
    )
    provisioner = FakeProvisioner()

    await _reconciler(
        engine_role_engine,
        provisioner=provisioner,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST="sha:new",
    ).reconcile(ws)

    assert [plan.image_digest for plan in provisioner.applied] == ["sha:new"]


# --- canary-by-workspace (Pipeline A stage 8) ---------------------------------
#
# A release sets both digests at once and the reconciler decides who moves when.
# Every test below is one row of that decision table, because the failure mode
# it guards is a rollout that reaches every tenant at once — which is the whole
# reason the plan asks for a canary rather than a deploy.


def _digest(name: str) -> str:
    """A digest nobody else in this module is using.

    The soak is a *fleet-wide* read — `_canary_has_soaked` walks every workspace
    in the database — and these tests share one. Distinct digests per test are
    what keep one test's broken canary from blocking another's promotion, and
    they are also what production looks like: two releases are never the same
    digest.
    """
    return f"sha:{name}-{uuid.uuid4().hex[:8]}"


async def _no_canaries(admin_engine: AsyncEngine) -> None:
    """Put the whole fleet back on `stable`.

    For the one case that cannot be built by adding rows: a deployment where
    nobody is a canary. Every other test in this module leaves canary rows
    behind, and "no canary programme" is a statement about all of them.
    """
    async with admin_engine.begin() as conn:
        rows = (await conn.execute(text("SELECT id FROM workspaces"))).all()
        for row in rows:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": str(row.id)}
            )
            await conn.execute(
                text(
                    "UPDATE workspace_runtimes SET release_channel = 'stable'"
                    " WHERE workspace_id = :ws"
                ),
                {"ws": str(row.id)},
            )


async def _ready_on(engine: AsyncEngine, ws: str, digest: str, **columns: Any) -> None:
    await _seed(
        engine,
        ws,
        status="ready",
        endpoint="dns:///rt:50051",
        image_digest=digest,
        **columns,
    )


async def test_a_canary_workspace_takes_the_new_build_first(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The canary channel is the whole mechanism: this workspace rolls while
    stable is still pointing at the previous digest."""
    old, new = _digest("old"), _digest("new")
    canary_ws = await _workspace(admin_engine)
    stable_ws = await _workspace(admin_engine)
    await _ready_on(admin_engine, canary_ws, old, release_channel="canary")
    await _ready_on(admin_engine, stable_ws, old)

    provisioner = FakeProvisioner()
    reconciler = _reconciler(
        engine_role_engine,
        provisioner=provisioner,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=old,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
    )
    await reconciler.reconcile(canary_ws)
    await reconciler.reconcile(stable_ws)

    assert [plan.image_digest for plan in provisioner.applied] == [new]


async def test_the_fleet_waits_for_the_canary_to_soak(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Promotion in flight: stable now names the digest the canary is running.

    The stable workspace keeps what it has until that digest has been healthy on
    the canary fleet for the soak window — which is the plan's "the reconciler
    rolls the rest only after 24 h of clean canary", expressed as a resolution
    rather than as a job that sleeps for a day.
    """
    old, new = _digest("old"), _digest("new")
    canary_ws = await _workspace(admin_engine)
    stable_ws = await _workspace(admin_engine)
    await _ready_on(
        admin_engine,
        canary_ws,
        new,
        release_channel="canary",
        status_since=datetime.now(UTC) - timedelta(hours=1),
    )
    await _ready_on(admin_engine, stable_ws, old)

    held = FakeProvisioner()
    await _reconciler(
        engine_role_engine,
        provisioner=held,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_SOAK_HOURS="24",
    ).reconcile(stable_ws)
    assert held.applied == [], "the fleet rolled before the canary had soaked"

    # Same fleet, half an hour of soak required instead of twenty-four.
    rolled = FakeProvisioner()
    await _reconciler(
        engine_role_engine,
        provisioner=rolled,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_SOAK_HOURS="0.5",
    ).reconcile(stable_ws)
    assert [plan.image_digest for plan in rolled.applied] == [new]


async def test_a_canary_that_broke_blocks_the_promotion(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """One unhealthy canary outranks any number of soaked ones.

    This is the case the whole mechanism exists for: the build that broke the
    workspaces which took it first must not reach the ones that did not.
    """
    old, new = _digest("old"), _digest("new")
    soaked = await _workspace(admin_engine)
    broken = await _workspace(admin_engine)
    stable_ws = await _workspace(admin_engine)
    long_ago = datetime.now(UTC) - timedelta(days=2)
    await _ready_on(admin_engine, soaked, new, release_channel="canary", status_since=long_ago)
    await _seed(
        admin_engine,
        broken,
        status="unhealthy",
        endpoint="dns:///rt:50051",
        image_digest=new,
        release_channel="canary",
        status_since=long_ago,
    )
    await _ready_on(admin_engine, stable_ws, old)

    provisioner = FakeProvisioner()
    await _reconciler(
        engine_role_engine,
        provisioner=provisioner,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_SOAK_HOURS="1",
    ).reconcile(stable_ws)

    assert provisioner.applied == []


async def test_a_deployment_with_no_canary_workspaces_rolls_immediately(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """No canary programme means nothing to wait for. Holding every rollout
    forever, waiting for a fleet nobody labelled, would be a footgun rather than
    a control — and it is the state every self-host deployment is in."""
    old, new = _digest("old"), _digest("new")
    stable_ws = await _workspace(admin_engine)
    await _ready_on(admin_engine, stable_ws, old)
    await _no_canaries(admin_engine)

    provisioner = FakeProvisioner()
    await _reconciler(
        engine_role_engine,
        provisioner=provisioner,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
    ).reconcile(stable_ws)

    assert [plan.image_digest for plan in provisioner.applied] == [new]


async def test_a_rollback_does_not_wait_for_anything(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The hold binds only while stable *is* the digest under canary. Pointing
    stable somewhere else is what a rollback is, and a rollback that has to soak
    for a day is not one."""
    previous, new = _digest("previous"), _digest("new")
    canary_ws = await _workspace(admin_engine)
    stable_ws = await _workspace(admin_engine)
    await _ready_on(admin_engine, canary_ws, new, release_channel="canary")
    await _ready_on(admin_engine, stable_ws, new)

    provisioner = FakeProvisioner()
    await _reconciler(
        engine_role_engine,
        provisioner=provisioner,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=previous,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
    ).reconcile(stable_ws)

    assert [plan.image_digest for plan in provisioner.applied] == [previous]


async def test_a_first_install_during_a_promotion_gets_the_current_stable(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The hold protects a *running* pod. A workspace provisioning its first
    runtime has none, and refusing to install one because someone else's canary
    is soaking would be the worse outcome."""
    new = _digest("new")
    canary_ws = await _workspace(admin_engine)
    fresh = await _workspace(admin_engine)
    await _ready_on(admin_engine, canary_ws, new, release_channel="canary")
    await _seed(admin_engine, fresh, status="requested")

    provisioner = FakeProvisioner()
    await _reconciler(
        engine_role_engine,
        provisioner=provisioner,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
    ).reconcile(fresh)

    assert [plan.image_digest for plan in provisioner.applied] == [new]


async def test_the_soak_verdict_is_cached_for_one_health_interval(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Stated as a test because it is a real, deliberate staleness.

    Recomputing the fleet's soak for every held workspace on every tick would
    make a promotion window quadratic in queries. The cost is that a rollout can
    begin up to one interval late — a minute against a soak measured in hours —
    and this is where that trade is written down.
    """
    old, new = _digest("old"), _digest("new")
    canary_ws = await _workspace(admin_engine)
    stable_ws = await _workspace(admin_engine)
    await _ready_on(admin_engine, canary_ws, new, release_channel="canary")
    await _ready_on(admin_engine, stable_ws, old)

    provisioner = FakeProvisioner()
    reconciler = _reconciler(
        engine_role_engine,
        provisioner=provisioner,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_SOAK_HOURS="1",
    )
    await reconciler.reconcile(stable_ws)
    assert provisioner.applied == []

    # The canary now looks soaked, but the verdict this tick was already taken.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": canary_ws}
        )
        await conn.execute(
            text("UPDATE workspace_runtimes SET status_since = :then WHERE workspace_id = :ws"),
            {"ws": canary_ws, "then": datetime.now(UTC) - timedelta(days=1)},
        )
    await reconciler.reconcile(stable_ws)
    assert provisioner.applied == []

    # A worker that started after the cache expired sees it immediately.
    fresh_provisioner = FakeProvisioner()
    await _reconciler(
        engine_role_engine,
        provisioner=fresh_provisioner,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_DIGEST=new,
        TAMTREE_APP_RUNTIME_CANARY_SOAK_HOURS="1",
    ).reconcile(stable_ws)
    assert [plan.image_digest for plan in fresh_provisioner.applied] == [new]


# --- every way a runtime fails to become ready --------------------------------


async def test_a_pod_that_cannot_be_dialed_while_provisioning_stays_provisioning(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """ "Not answering yet" is the normal first ten seconds of a pod's life. It
    is recorded with a reason and retried, not called a failure."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="provisioning", endpoint="dns:///rt:50051")
    probe = FakeProbe(RuntimeObservation(error="its App Runtime is not answering yet"))

    result = await _reconciler(
        engine_role_engine, provisioner=FakeProvisioner(), probe=probe
    ).reconcile(ws)

    assert result.status == "provisioning"
    row = await _row(engine_role_engine, ws)
    assert row.status_reason == "its App Runtime is not answering yet"
    # Nothing was learned about the pod, so nothing about the pod is recorded —
    # a stale `last_health_at` would make an unreachable runtime look freshly
    # verified to the admission check that reads it.
    assert row.last_health_at is None


async def test_a_runtime_that_never_comes_up_is_eventually_failed(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`failed` exists so that "provisioning" cannot mean "forever". A tenant
    told their runtime is starting for an hour has been told nothing."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="provisioning",
        status_since=datetime.now(UTC) - timedelta(hours=1),
        endpoint="dns:///rt:50051",
    )
    probe = FakeProbe(RuntimeObservation(error="its App Runtime is not answering yet"))

    result = await _reconciler(
        engine_role_engine, provisioner=FakeProvisioner(), probe=probe
    ).reconcile(ws)

    assert result.status == "failed"
    assert (await _row(engine_role_engine, ws)).status_reason is not None


async def test_a_ready_runtime_that_stops_answering_becomes_unhealthy(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """And with it the lift goes: the next publish in that workspace refuses,
    which is the whole reason the sweep re-probes `ready` rows at all."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        endpoint="dns:///rt:50051",
        contract_version=1,
        isolation=FLOOR,
    )
    probe = FakeProbe(RuntimeObservation(error="its App Runtime is not answering yet"))

    result = await _reconciler(engine_role_engine, probe=probe).reconcile(ws)

    assert (result.status, result.changed) == ("unhealthy", True)


async def test_a_pod_that_lost_the_boundary_it_was_installed_with_is_unhealthy_at_once(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """It answered, and what it said disqualifies it — a *reported* state, not a
    transient one. Waiting it out would leave admission reading a row that says
    a pod meets a floor the pod has just denied meeting.

    The health question is *mismatch*, not shortfall: this deployment installs
    with `gvisor` (the default) and got a pod on the host kernel, so the cluster
    took the boundary away underneath it. A deployment that asked for no
    runtimeClass is the test below."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="ready", endpoint="dns:///rt:50051", isolation=FLOOR)
    probe = FakeProbe(healthy(isolation={"runtime_class": ""}))

    result = await _reconciler(engine_role_engine, probe=probe).reconcile(ws)

    assert result.status == "unhealthy"
    assert "gvisor" in (result.reason or "")


async def test_a_single_tenant_deployment_gets_the_pod_it_asked_for(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`TAMTREE_APP_RUNTIME_RUNTIME_CLASS=""` — an operator declaring the
    cluster single-tenant. The pod reports no runtimeClass because none was
    installed, which is not a fault, so the runtime is `ready`: its Apps run,
    and `evaluate_lift` refuses its Code steps for the floor it does not meet.
    """
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="provisioning", endpoint="dns:///rt:50051")
    probe = FakeProbe(healthy(isolation={"runtime_class": ""}))

    result = await _reconciler(
        engine_role_engine, probe=probe, TAMTREE_APP_RUNTIME_RUNTIME_CLASS=""
    ).reconcile(ws)

    assert (result.status, result.reason) == ("ready", None)


async def test_a_single_tenant_deployment_still_notices_a_broken_pod(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The runtimeClass is the only element an operator can declare away. A pod
    reporting no seccomp profile is a fault on any deployment, because no
    setting asked for one."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="ready", endpoint="dns:///rt:50051", isolation=FLOOR)
    probe = FakeProbe(healthy(isolation={"runtime_class": "", "seccomp_enforced": False}))

    result = await _reconciler(
        engine_role_engine, probe=probe, TAMTREE_APP_RUNTIME_RUNTIME_CLASS=""
    ).reconcile(ws)

    assert result.status == "unhealthy"
    assert "seccomp" in (result.reason or "")


async def test_a_pod_speaking_another_contract_major_is_refused_not_negotiated(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The same refusal the client makes on the wire, made here so the row never
    tells admission that a runtime this build cannot speak to is usable."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="ready", endpoint="dns:///rt:50051")
    probe = FakeProbe(healthy(contract_version=2))

    result = await _reconciler(engine_role_engine, probe=probe).reconcile(ws)

    assert result.status == "unhealthy"
    assert "contract v2" in (result.reason or "")


async def test_an_unhealthy_runtime_that_recovers_becomes_ready_again(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Nothing about `unhealthy` is sticky. The row says what the last probe
    saw, which is what lets a workspace recover without an operator."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="unhealthy", endpoint="dns:///rt:50051")

    result = await _reconciler(engine_role_engine, probe=FakeProbe(healthy())).reconcile(ws)

    assert (result.status, result.changed) == ("ready", True)


async def test_a_failed_helm_apply_is_recorded_and_the_pod_is_not_dialed(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """There is nothing to dial: the apply is what would have created it.
    Probing anyway would report "not answering" and hide the real reason, which
    is the one an operator can act on."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="requested")
    probe = FakeProbe(healthy())

    result = await _reconciler(
        engine_role_engine, provisioner=FakeProvisioner(fails=1), probe=probe
    ).reconcile(ws)

    assert result.status == "provisioning"
    assert "helm" in (result.reason or "")
    assert probe.dialed == []


# --- the chaos gate: a pod dies mid-call --------------------------------------


async def test_a_reconcile_that_dies_mid_call_leaves_a_row_the_retry_can_use(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The batch gate. The activity's first attempt is killed inside the probe —
    after the status write, before anything was observed — and the retry has to
    converge without a hand on it.

    What makes that safe is that every write is idempotent and the row is
    re-read at the start of each attempt: the dead attempt leaves `provisioning`
    (true — the chart is installed), and the retry probes, succeeds, and marks
    `ready`. Nothing here is a compensation path; there is nothing to compensate.
    """
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="requested")
    provisioner = FakeProvisioner()
    probe = FakeProbe(ConnectionResetError("the pod went away mid-call"), healthy())
    reconciler = _reconciler(engine_role_engine, provisioner=provisioner, probe=probe)

    with pytest.raises(ConnectionResetError):
        await reconciler.reconcile(ws)

    interrupted = await _row(engine_role_engine, ws)
    assert interrupted.status == "provisioning"
    assert interrupted.last_health_at is None

    result = await reconciler.reconcile(ws)

    assert (result.status, result.changed) == ("ready", True)
    # The retry re-applied (the row was not `ready`), which is exactly what the
    # provisioner's idempotence is for — two installs of one release, one pod.
    assert len(provisioner.applied) == 2


# --- releasing a runtime ------------------------------------------------------


async def test_the_pod_is_torn_down_before_the_row_that_tracks_it(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Order is the whole of it. Dropping the row first would leave a pod
    running for a tenant the control plane no longer believes has one —
    untracked compute, with nothing left that knows to go and stop it."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="deprovisioning", endpoint="dns:///rt:50051")
    provisioner = FakeProvisioner()

    result = await _reconciler(engine_role_engine, provisioner=provisioner).reconcile(ws)

    assert result.status == "deprovisioning"
    assert provisioner.removed == [ws]
    # "No row" means "nothing is running for this tenant", which is only true
    # because the row goes last.
    assert await _row(engine_role_engine, ws) is None


async def test_a_release_that_fails_to_tear_down_keeps_its_row(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The same rule from the other side: an uninstall that raised may have left
    the pod up, so the row stays and the next tick tries again."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="deprovisioning")

    class Stubborn(FakeProvisioner):
        async def remove(self, workspace_id: str, *, namespace: str) -> None:
            raise RuntimeError("helm uninstall failed")

    with pytest.raises(RuntimeError):
        await _reconciler(engine_role_engine, provisioner=Stubborn()).reconcile(ws)

    assert await _row(engine_role_engine, ws) is not None


# --- deployments that provision nothing ---------------------------------------


async def test_a_deployment_with_no_chart_never_invents_an_endpoint(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Self-host and dev: something else owns the pod. Fabricating the address
    the hosted chart *would* have used would make the resolver hand the driver a
    target nothing answers on, and the failure would look like a broken pod
    rather than a deployment that provisions none."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="requested")
    probe = FakeProbe(healthy())

    result = await _reconciler(engine_role_engine, provisioner=None, probe=probe).reconcile(ws)

    assert result.status == "provisioning"
    assert "does not provision" in (result.reason or "")
    assert probe.dialed == []


async def test_the_reconciler_is_built_without_a_provisioner_unless_a_chart_is_set() -> None:
    """An absent provisioner cannot be called by mistake, which is why the
    difference between "owns a fleet" and "owns nothing" is the absence of a
    component rather than a flag inside one."""
    engine = None  # the constructor holds it; nothing here connects
    unset = build_workspace_runtime_reconciler(engine, settings=settings())  # type: ignore[arg-type]
    assert unset._provisioner is None
    configured = build_workspace_runtime_reconciler(
        engine,  # type: ignore[arg-type]
        settings=settings(TAMTREE_APP_RUNTIME_CHART="oci://ghcr.io/tamtree/workspace-runtime"),
    )
    assert configured._provisioner is not None


# --- scale to zero, and back ------------------------------------------


async def test_an_idle_runtime_is_scaled_to_zero(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Closes here: a runtime nobody has used for `idle_gc_seconds` costs
    its tenant nothing until the next step. The row keeps its endpoint, contract
    major and isolation report, because all three were true when it last served
    and will be true again — and admission reads exactly those fields."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        endpoint="dns:///rt:50051",
        contract_version=1,
        isolation=FLOOR,
        last_used_at=datetime.now(UTC) - timedelta(hours=1),
    )
    provisioner = FakeProvisioner()

    result = await _reconciler(engine_role_engine, provisioner=provisioner).reconcile(ws)

    assert (result.status, result.changed) == ("sleeping", True)
    assert provisioner.scaled == [False]
    row = await _row(engine_role_engine, ws)
    assert row.endpoint == "dns:///rt:50051"
    assert row.isolation == FLOOR


async def test_a_busy_runtime_is_left_alone(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        endpoint="dns:///rt:50051",
        last_used_at=datetime.now(UTC),
    )
    provisioner = FakeProvisioner()

    result = await _reconciler(engine_role_engine, provisioner=provisioner).reconcile(ws)

    assert result.status == "ready"
    assert provisioner.scaled == []


async def test_a_workspace_can_opt_out_of_sleeping(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`idle_gc_seconds = 0` is "keep it warm" — a real request, and a settable
    one rather than an argument to have."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        endpoint="dns:///rt:50051",
        idle_gc_seconds=0,
        last_used_at=datetime.now(UTC) - timedelta(days=7),
    )
    provisioner = FakeProvisioner()

    result = await _reconciler(engine_role_engine, provisioner=provisioner).reconcile(ws)

    assert result.status == "ready"
    assert provisioner.scaled == []


async def test_a_runtime_that_was_never_used_still_sleeps(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Otherwise a workspace that provisioned a runtime and never ran anything
    keeps a pod forever, which is precisely the bill scale-to-zero exists to stop.
    Idleness counts from when it became ready."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        endpoint="dns:///rt:50051",
        status_since=datetime.now(UTC) - timedelta(hours=2),
        last_used_at=None,
    )

    result = await _reconciler(engine_role_engine, provisioner=FakeProvisioner()).reconcile(ws)

    assert result.status == "sleeping"


async def test_a_deployment_that_cannot_scale_never_records_that_it_did(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Sleeping is an action on a cluster. A control plane with no provisioner
    would be writing down a pod state it has no way to have caused."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        endpoint="dns:///rt:50051",
        last_used_at=datetime.now(UTC) - timedelta(hours=1),
    )

    result = await _reconciler(engine_role_engine, provisioner=None).reconcile(ws)

    assert result.status != "sleeping"


async def test_the_sweep_does_not_probe_a_sleeping_runtime(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """There is nothing listening — that is the point. Probing it would report
    "unreachable" and demote a perfectly healthy idle workspace every minute."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="sleeping", endpoint="dns:///rt:50051")

    assert ws not in await _reconciler(engine_role_engine).scan(limit=50)


async def test_a_wake_that_never_lands_ends_unhealthy_not_failed(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Where it lands matters. A provision that never succeeded may have created
    nothing and needs an operator; a wake that never landed is a runtime that
    existed an hour ago, so the next tick rolls it rather than writing it off."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="waking",
        endpoint="dns:///rt:50051",
        status_since=datetime.now(UTC) - timedelta(hours=1),
    )
    probe = FakeProbe(RuntimeObservation(error="its App Runtime is not answering yet"))

    result = await _reconciler(
        engine_role_engine, provisioner=FakeProvisioner(), probe=probe
    ).reconcile(ws)

    assert result.status == "unhealthy"


async def test_a_wake_still_in_progress_is_reported_as_waking(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Not `provisioning`: nothing is being created. Saying so would tell an
    admin watching the panel that their runtime is being rebuilt."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="waking", endpoint="dns:///rt:50051")
    probe = FakeProbe(RuntimeObservation(error="its App Runtime is not answering yet"))

    result = await _reconciler(
        engine_role_engine, provisioner=FakeProvisioner(), probe=probe
    ).reconcile(ws)

    assert result.status == "waking"


async def test_a_woken_runtime_is_recorded_ready_by_the_next_tick(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The dispatch path does not write `ready` — it wakes the pod and gets on
    with the step. Confirming what the pod is remains the reconciler's, so the
    row catches up here with the full observation."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="waking", endpoint="dns:///rt:50051")

    result = await _reconciler(
        engine_role_engine, provisioner=FakeProvisioner(), probe=FakeProbe(healthy())
    ).reconcile(ws)

    assert (result.status, result.changed) == ("ready", True)


# --- the waker ---------------------------------------------------------------


async def test_the_waker_scales_up_and_waits_for_the_pod_to_serve() -> None:
    provisioner = FakeProvisioner()
    probe = FakeProbe(RuntimeObservation(error="not yet"), healthy())
    waker = RuntimeWaker(
        provisioner, probe, namespace="tamtree-runtimes", timeout_s=5, poll_interval_s=0.01
    )

    assert await waker("ws-1", "dns:///rt:50051") is True
    assert provisioner.scaled == [True]
    assert len(probe.dialed) == 2


async def test_the_waker_gives_up_rather_than_holding_the_step_forever() -> None:
    """Past the bound the step fails with a reason. Holding a worker slot until
    the step's own timeout would tell the user nothing they can act on."""
    probe = FakeProbe(RuntimeObservation(error="not yet"))
    waker = RuntimeWaker(
        FakeProvisioner(), probe, namespace="ns", timeout_s=0.05, poll_interval_s=0.01
    )

    assert await waker("ws-1", "dns:///rt:50051") is False


async def test_a_wake_that_cannot_scale_up_fails_rather_than_polls() -> None:
    """There is nothing to wait for: the scale is what would have started the
    pod. Polling anyway would burn the whole timeout to reach the same answer."""
    probe = FakeProbe(healthy())
    waker = RuntimeWaker(
        FakeProvisioner(fails=99), probe, namespace="ns", timeout_s=5, poll_interval_s=0.01
    )

    assert await waker("ws-1", "dns:///rt:50051") is False
    assert probe.dialed == []


def test_no_chart_means_nothing_can_be_woken() -> None:
    """Not a degraded wake — a deployment with no way to bring a pod back, where
    a sleeping runtime is a failed step with a legible reason."""
    assert build_workspace_runtime_waker(settings=settings()) is None
    assert (
        build_workspace_runtime_waker(
            settings=settings(TAMTREE_APP_RUNTIME_CHART="oci://ghcr.io/tamtree/workspace-runtime")
        )
        is not None
    )


# --- the pod's one way out (batch 5) ------------------------------------------


async def test_a_pod_is_told_its_own_gateway_port_and_no_one_elses(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The chart renders the pod's egress NetworkPolicy from these two values,
    which is why the port belongs in the chart and not only in a proxy env var:
    the CNI is what stops this tenant reaching another tenant's listener, and it
    can only enforce a number it was given."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="requested")
    provisioner = FakeProvisioner()
    reconciler = PgWorkspaceRuntimeReconciler(
        engine_role_engine,
        settings=settings(TAMTREE_APP_RUNTIME_EGRESS_CHART="charts/egress-gateway"),
        provisioner=provisioner,
        probe=FakeProbe(healthy()),
        egress=build_egress_gateway_reconciler(
            engine_role_engine,
            settings=settings(TAMTREE_APP_RUNTIME_EGRESS_CHART="charts/egress-gateway"),
        ),
    )

    await reconciler.reconcile(ws)

    plan = provisioner.applied[-1]
    assert plan.egress_host == "tamtree-egress.tamtree.svc.cluster.local"
    assert plan.egress_port == (await _row(admin_engine, ws)).egress_port
    assert plan.egress_namespace == "tamtree"


async def test_a_deployment_with_no_gateway_installs_pods_with_no_egress(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Not a pod pointed at a gateway nobody writes policy into — that would give
    it one permitted destination that refuses everything, which looks configured
    and is worse than the honest default. No gateway means the chart's own
    default applies: egress is DNS and nothing else."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="requested")
    provisioner = FakeProvisioner()
    reconciler = _reconciler(engine_role_engine, provisioner=provisioner)

    await reconciler.reconcile(ws)

    plan = provisioner.applied[-1]
    assert (plan.egress_host, plan.egress_port) == ("", 0)


def test_a_half_configured_gateway_is_no_gateway_at_all() -> None:
    """Host and port together or not at all. A host with no port would open the
    NetworkPolicy to the gateway pod's *whole* port range, which is every other
    tenant's listener — the port is not a detail of the address here, it is the
    half that makes the address a tenant boundary."""
    plan = RuntimePlan(
        workspace_id="ws-1",
        namespace="tamtree-runtimes",
        image_digest="sha256:abc",
        cpu_millis=1000,
        memory_mb=1024,
        idle_gc_seconds=300,
        mtls_secret="tls",
        egress_host="tamtree-egress.tamtree.svc.cluster.local",
        egress_port=0,
    )

    assert HelmRuntimeProvisioner._egress_values(plan) == {}


# --- the Secret the pod mounts -----------------------------------------


class FakeSecrets:
    """A cluster that answers about one Secret, however the test needs it to."""

    def __init__(self, *answers: SecretObservation) -> None:
        self._answers = list(answers) or [_secret()]
        self.inspected: list[str] = []

    async def inspect(self, name: str, *, namespace: str) -> SecretObservation:
        self.inspected.append(name)
        return self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]


def _secret(**overrides: Any) -> SecretObservation:
    fields: dict[str, Any] = {
        "found": True,
        "resource_version": "4021",
        "keys": frozenset(MTLS_SECRET_KEYS),
        **overrides,
    }
    return SecretObservation(**fields)


def test_the_floor_accepts_exactly_a_pods_own_identity() -> None:
    assert (
        secret_shortfall(_secret(), workspace_id="ws-1", secret_name="tamtree-rt-ws-1-tls") is None
    )


def test_a_secret_that_grew_a_key_is_named_not_shrugged_at() -> None:
    """Overview risk 3 arriving. The one Secret this pod mounts is where
    credentials would land if anything ever put them somewhere convenient, and
    the pod cannot check its own Secret — so the control plane does, and says
    which key appeared. The key's *name*, never its value."""
    shortfall = secret_shortfall(
        _secret(keys=frozenset(MTLS_SECRET_KEYS | {"stripe-api-key"})),
        workspace_id="ws-1",
        secret_name="tamtree-rt-ws-1-tls",
    )

    assert shortfall is not None
    assert "stripe-api-key" in shortfall


def test_a_secret_issued_for_another_workspace_is_refused() -> None:
    """The single failure mTLS exists to prevent: a pod serving another tenant's
    identity. A name cannot catch it — two releases can be made to name one
    Secret — so the chart stamps the workspace on the Secret and this reads it."""
    shortfall = secret_shortfall(
        _secret(workspace_id="ws-2"), workspace_id="ws-1", secret_name="tamtree-rt-ws-1-tls"
    )

    assert shortfall == "its mTLS Secret was issued for a different workspace"


def test_an_unlabelled_secret_is_accepted_rather_than_treated_as_a_mismatch() -> None:
    """A platform running its own PKI may label nothing, and that is a supported
    shape the chart documents. Refusing it would make this check a compatibility
    break rather than a control — and the deployments it would break are exactly
    the ones that never had the failure it detects."""
    assert (
        secret_shortfall(
            _secret(workspace_id=None), workspace_id="ws-1", secret_name="tamtree-rt-ws-1-tls"
        )
        is None
    )


async def test_a_runtime_whose_identity_has_not_been_issued_is_not_dialed(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Waiting on cert-manager used to surface as "the runtime never became
    ready" with nothing to act on. It now says which step has not happened, and
    it stays `provisioning` — an issuer taking a minute is the ordinary first
    minute of a runtime's life, not a failure."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="provisioning")
    probe = FakeProbe(healthy())
    reconciler = _reconciler(
        engine_role_engine,
        provisioner=FakeProvisioner(),
        probe=probe,
        secrets=FakeSecrets(SecretObservation(found=False)),
    )

    result = await reconciler.reconcile(ws)

    assert result.status == "provisioning"
    assert "has not been issued yet" in (result.reason or "")
    # Never asked whether it is healthy: a healthy answer from a pod whose
    # identity is wrong is the more convincing of the two facts and the wrong
    # one to act on.
    assert probe.dialed == []


async def test_a_secret_carrying_more_than_an_identity_takes_the_runtime_down(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="ready", isolation=FLOOR, contract_version=1)
    reconciler = _reconciler(
        engine_role_engine,
        provisioner=FakeProvisioner(),
        probe=FakeProbe(healthy()),
        secrets=FakeSecrets(_secret(keys=frozenset(MTLS_SECRET_KEYS | {"oauth-refresh-token"}))),
    )

    result = await reconciler.reconcile(ws)

    assert result.status == "unhealthy"
    assert "oauth-refresh-token" in (result.reason or "")


async def test_a_rotated_certificate_rolls_the_pod(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """A mounted Secret updates in place, but Envoy read those files at boot.
    Without this the rotation is invisible until the chain expires, and edge ⑦
    goes down for that tenant at a moment unrelated to any deploy."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        isolation=FLOOR,
        contract_version=1,
        image_digest="sha256:" + "a" * 64,
    )
    provisioner = FakeProvisioner()
    reconciler = _reconciler(
        engine_role_engine,
        provisioner=provisioner,
        probe=FakeProbe(healthy()),
        secrets=FakeSecrets(_secret(resource_version="4021")),
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST="sha256:" + "a" * 64,
    )

    # First tick: the version is new to the row, so the pod is rolled with it.
    await reconciler.reconcile(ws)
    assert provisioner.applied[-1].mtls_version == "4021"
    assert (await _row(admin_engine, ws)).mtls_resource_version == "4021"

    # Second tick: nothing rotated, so nothing is re-applied. A steady fleet must
    # not roll every tenant's runtime once a minute.
    applied = len(provisioner.applied)
    await reconciler.reconcile(ws)
    assert len(provisioner.applied) == applied


async def test_a_deployment_that_inspects_nothing_still_reconciles(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """No inspector is the self-host and dev shape, and it is a weaker claim
    than a checked one — so it is expressed as the absence of the component
    rather than as a flag that would make an unchecked Secret look checked."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="provisioning")
    reconciler = _reconciler(engine_role_engine, provisioner=FakeProvisioner())

    result = await reconciler.reconcile(ws)

    assert result.status == "ready"
    assert (await _row(admin_engine, ws)).mtls_resource_version is None


# --- the flip, written down --------------------------------------------


async def _audit(engine: AsyncEngine, workspace_id: str) -> list[Any]:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT action, metadata FROM audit_log WHERE workspace_id = :ws"
                        " AND action LIKE 'app_runtime.code%' ORDER BY created_at"
                    ),
                    {"ws": workspace_id},
                )
            ).all()
        )


async def test_a_runtime_becoming_ready_is_recorded_as_the_entitlement_arriving(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The lift is never cached, which makes it a query — and a query leaves no
    trace. The transition is the event, and this reconciler is the only thing
    that sees a transition rather than a state."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="provisioning")
    reconciler = _reconciler(engine_role_engine, provisioner=FakeProvisioner())

    await reconciler.reconcile(ws)

    rows = await _audit(admin_engine, ws)
    assert [row.action for row in rows] == ["app_runtime.code_admitted"]
    assert rows[0].metadata["to_status"] == "ready"


async def test_a_runtime_going_unhealthy_says_when_and_why_code_stopped_being_admitted(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Without this a workspace stops being allowed to run code at 14:03 and
    nothing anywhere says so — the next publish just fails, and whoever reads
    the 403 has no way to learn when the ground moved."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="ready", isolation=FLOOR, contract_version=1)
    reconciler = _reconciler(
        engine_role_engine,
        provisioner=FakeProvisioner(),
        probe=FakeProbe(healthy(isolation={"runtime_class": ""})),
    )

    await reconciler.reconcile(ws)

    rows = await _audit(admin_engine, ws)
    assert [row.action for row in rows] == ["app_runtime.code_refused"]
    assert "gvisor" in rows[0].metadata["reason"]
    assert rows[0].metadata["from_status"] == "ready"


async def test_scaling_to_zero_is_not_the_entitlement_going_away(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`ready → sleeping` is a cost optimisation, and admission lifts for both —
    a sleeping runtime exists, met the floor when it last served, and a dispatch
    brings it back. Auditing it would fill the log with movement that changes
    nothing about who may run code, and would tell an admin their entitlement
    flickers with traffic."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        isolation=FLOOR,
        contract_version=1,
        last_used_at=datetime.now(UTC) - timedelta(hours=2),
    )
    reconciler = _reconciler(engine_role_engine, provisioner=FakeProvisioner())

    result = await reconciler.reconcile(ws)

    assert result.status == "sleeping"
    assert await _audit(admin_engine, ws) == []


# --- what actually reaches kubectl --------------------------------------------


def _fake_kubectl(tmp_path: Path, *, stdout: str = "", stderr: str = "", code: int = 0) -> str:
    """A `kubectl` that answers however the test needs. Shelling is the thing
    under test here — a mock of the inspector would prove nothing about the two
    parts that can actually be wrong: the flags and the parse."""
    script = tmp_path / "kubectl"
    script.write_text(
        "#!/bin/sh\n"
        f"printf %s {shlex.quote(stdout)}\n"
        f"printf %s {shlex.quote(stderr)} >&2\n"
        f"exit {code}\n"
    )
    script.chmod(0o755)
    return str(script)


async def test_the_inspector_reads_key_names_and_never_their_values(tmp_path: Path) -> None:
    """The values are the pod's private key. They cross the pipe because
    `-o json` is the only output form that can enumerate `data`'s keys, and they
    stop in the expression that parses it — nothing here stores, logs or raises
    them."""
    payload = json.dumps(
        {
            "metadata": {
                "resourceVersion": "88213",
                "labels": {"tamtree.io/workspace-id": "ws-1"},
            },
            "data": {"tls.crt": "aGVsbG8=", "tls.key": "c2VjcmV0", "ca.crt": "Y2E="},
        }
    )
    inspector = KubectlSecretInspector(kubectl_bin=_fake_kubectl(tmp_path, stdout=payload))

    observation = await inspector.inspect("tamtree-rt-ws-1-tls", namespace="tamtree-runtimes")

    assert observation.found is True
    assert observation.resource_version == "88213"
    assert observation.keys == MTLS_SECRET_KEYS
    assert observation.workspace_id == "ws-1"
    # The material is nowhere on the object that leaves this call.
    assert "c2VjcmV0" not in repr(observation)


async def test_a_secret_that_is_not_there_is_not_an_error(tmp_path: Path) -> None:
    """ "Not issued yet" and "the control plane cannot see its own cluster" are
    different tickets, and only the first is a reason to keep waiting."""
    inspector = KubectlSecretInspector(
        kubectl_bin=_fake_kubectl(
            tmp_path, stderr='Error from server (NotFound): secrets "x" not found', code=1
        )
    )

    observation = await inspector.inspect("x", namespace="tamtree-runtimes")

    assert (observation.found, observation.error) == (False, None)


async def test_a_cluster_that_cannot_be_reached_refuses_rather_than_reports_empty(
    tmp_path: Path,
) -> None:
    """An unreadable Secret must not look like a Secret with no keys — that
    would read as a shortfall in the *tenant's* runtime for a fault that was
    ours, and take their entitlement away for it."""
    inspector = KubectlSecretInspector(
        kubectl_bin=_fake_kubectl(tmp_path, stderr="Unable to connect to the server", code=1)
    )

    observation = await inspector.inspect("x", namespace="tamtree-runtimes")

    assert observation.error is not None
    assert observation.found is False


async def test_losing_the_floor_without_losing_ready_is_still_audited(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The flip the split made possible, and the one that would have gone
    unrecorded: an operator empties `TAMTREE_APP_RUNTIME_RUNTIME_CLASS`, every
    pod comes back below the floor, no row leaves `ready` — and every workspace
    on the deployment has just lost `code_node`."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="ready", endpoint="dns:///rt:50051", isolation=FLOOR)
    reconciler = _reconciler(
        engine_role_engine,
        provisioner=FakeProvisioner(),
        probe=FakeProbe(healthy(isolation={"runtime_class": ""})),
        TAMTREE_APP_RUNTIME_RUNTIME_CLASS="",
    )

    result = await reconciler.reconcile(ws)

    assert (result.status, result.changed) == ("ready", False)
    rows = await _audit(admin_engine, ws)
    assert [row.action for row in rows] == ["app_runtime.code_refused"]
    assert "kernel-isolating" in rows[0].metadata["reason"]


async def test_a_below_floor_runtime_is_not_re_audited_every_tick(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """It is the standing condition of a single-tenant deployment, not an event
    in it. One row when it changes, and none after."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="ready",
        endpoint="dns:///rt:50051",
        isolation={"runtime_class": "", **{k: v for k, v in FLOOR.items() if k != "runtime_class"}},
    )
    reconciler = _reconciler(
        engine_role_engine,
        provisioner=FakeProvisioner(),
        probe=FakeProbe(healthy(isolation={"runtime_class": ""})),
        TAMTREE_APP_RUNTIME_RUNTIME_CLASS="",
    )

    await reconciler.reconcile(ws)
    await reconciler.reconcile(ws)

    assert await _audit(admin_engine, ws) == []


@pytest.mark.parametrize("runtime_class", ["gvisor", ""])
async def test_the_provisioner_installs_the_runtime_class_the_deployment_set(
    monkeypatch: pytest.MonkeyPatch, runtime_class: str
) -> None:
    """One setting, both charts. Two settings for one kernel boundary is how the
    workspace pod and the App pod beside it come to disagree about it — so the
    value is passed explicitly rather than left to each chart's own default."""
    recorded: list[list[str]] = []

    async def fake_run(args: list[str], *, helm_bin: str, timeout_s: float) -> None:
        recorded.append(args)

    monkeypatch.setattr("tamtree_server.apps.runtime_reconciler.run_helm", fake_run)

    await HelmRuntimeProvisioner("/charts/workspace-runtime", runtime_class=runtime_class).ensure(
        RuntimePlan(
            workspace_id="ws-1",
            namespace="tamtree-runtimes",
            image_digest="sha256:abc",
            cpu_millis=500,
            memory_mb=512,
            idle_gc_seconds=900,
            mtls_secret="tamtree-runtime-ws-1",
        )
    )

    assert [f"isolation.runtimeClass={runtime_class}"] == [
        value for value in recorded[0] if value.startswith("isolation.runtimeClass=")
    ]


def test_the_deployment_setting_reaches_the_provisioner_at_boot(
    engine_role_engine: AsyncEngine,
) -> None:
    reconciler = build_workspace_runtime_reconciler(
        engine_role_engine,
        settings=settings(
            TAMTREE_APP_RUNTIME_CHART="/charts/workspace-runtime",
            TAMTREE_APP_RUNTIME_RUNTIME_CLASS="",
        ),
    )
    provisioner = reconciler._provisioner
    assert isinstance(provisioner, HelmRuntimeProvisioner)
    assert provisioner._runtime_class == ""


# --- a reconcile never overwrites a decision made while it ran -----------------


async def _set_status(engine: AsyncEngine, workspace_id: str, status: str) -> None:
    """What the API's release and re-request do to the row: a new status, and
    a new `status_since`."""
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "UPDATE workspace_runtimes SET status = :status, status_since = now(),"
                " updated_at = now() WHERE workspace_id = :ws"
            ),
            {"ws": workspace_id, "status": status},
        )


class InterleavingProbe(FakeProbe):
    """A pod that answers healthy, after someone changed the row mid-probe."""

    def __init__(self, engine: AsyncEngine, workspace_id: str, status: str) -> None:
        super().__init__(healthy())
        self._engine, self._ws, self._status = engine, workspace_id, status

    async def probe(self, endpoint: str) -> RuntimeObservation:
        await _set_status(self._engine, self._ws, self._status)
        return await super().probe(endpoint)


async def test_a_release_during_the_probe_is_not_overwritten_with_ready(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The admin releases while a tick is dialing the pod. Writing `ready` over
    `deprovisioning` would keep the pod running and billing and reopen code
    admission; the release must survive, for the next tick to act on."""
    ws = await _workspace(admin_engine)
    await _seed(
        admin_engine,
        ws,
        status="unhealthy",
        endpoint=runtime_endpoint(ws, namespace="tamtree-runtimes"),
        isolation=FLOOR,
        contract_version=1,
    )
    probe = InterleavingProbe(admin_engine, ws, "deprovisioning")

    result = await _reconciler(engine_role_engine, probe=probe).reconcile(ws)

    assert result.changed is False
    row = await _row(engine_role_engine, ws)
    assert row.status == "deprovisioning"
    # And the next tick releases it.
    provisioner = FakeProvisioner()
    await _reconciler(engine_role_engine, provisioner=provisioner).reconcile(ws)
    assert provisioner.removed == [ws]
    assert await _row(engine_role_engine, ws) is None


async def test_a_release_during_an_install_is_not_overwritten(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="requested")
    probe = InterleavingProbe(admin_engine, ws, "deprovisioning")

    result = await _reconciler(
        engine_role_engine, provisioner=FakeProvisioner(), probe=probe
    ).reconcile(ws)

    assert result.changed is False
    assert (await _row(engine_role_engine, ws)).status == "deprovisioning"


class ReRequestDuringRemove(FakeProvisioner):
    def __init__(self, engine: AsyncEngine) -> None:
        super().__init__()
        self._engine = engine

    async def remove(self, workspace_id: str, *, namespace: str) -> None:
        await super().remove(workspace_id, namespace=namespace)
        await _set_status(self._engine, workspace_id, "requested")


async def test_a_re_request_during_the_uninstall_keeps_its_row(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The API answered 201 to the new request; deleting its row would leave
    the workspace with no runtime and nothing that will ever install one."""
    ws = await _workspace(admin_engine)
    await _seed(admin_engine, ws, status="deprovisioning", endpoint="dns:///rt:50051")
    provisioner = ReRequestDuringRemove(admin_engine)

    result = await _reconciler(engine_role_engine, provisioner=provisioner).reconcile(ws)

    assert provisioner.removed == [ws]
    assert result.changed is False
    row = await _row(engine_role_engine, ws)
    assert row is not None and row.status == "requested"

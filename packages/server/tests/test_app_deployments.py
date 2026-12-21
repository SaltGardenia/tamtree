"""Which App versions get a pod, and what happens to the ones that stop.

Against a real Postgres, as **`tamtree_engine`** — the role the worker sweeps
as — because the desired set is a query and the query is the whole component.
The helm half is faked: what is worth testing here is the *decision* (which
releases should exist, which should go, and what values they carry), not that
`helm upgrade` shells.

Three properties carry this module:

1. **A pod exists for what a flow can still call.** Not for every ready version
   — an App with forty published versions has two or three anyone can reach, and
   running the rest is paying for history.
2. **The name is the address.** `app-<app_id>-v<version>` is composed here, in
   the chart, and in the runtime repo's `app_target.py`. A disagreement installs
   cleanly and tells a publisher their App is not running, forever.
3. **The sweep converges.** It computes a desired set and makes the cluster
   match, so a missed tick, a duplicated tick and a half-finished one all come
   right on the next one.
"""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.apps.builds import image_repository
from tamtree_server.apps.deployments import (
    AppDeploymentPlan,
    HelmAppDeployer,
    PgAppDeploymentReconciler,
    app_release_name,
    build_app_deployment_reconciler,
)
from tamtree_server.platform.settings import Settings

DIGEST = "sha256:" + "e" * 64


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "TAMTREE_APP_BUILD_REGISTRY": "registry.tamtree.svc:5000",
        "TAMTREE_APP_RUNTIME_APP_CHART": "/opt/tamtree-runtime/deploy/charts/app-runtime",
        "TAMTREE_APP_RUNTIME_NAMESPACE": "tamtree-runtimes",
    }
    values.update(overrides)
    return Settings(**values)


class FakeDeployer:
    """A cluster that remembers what it was told to hold."""

    def __init__(self, present: set[str] | None = None) -> None:
        self.ensured: list[AppDeploymentPlan] = []
        self.removed: list[str] = []
        self._present = set(present or ())

    async def ensure(self, plan: AppDeploymentPlan) -> None:
        self.ensured.append(plan)
        self._present.add(plan.release)

    async def remove(self, release: str, *, namespace: str) -> None:
        self.removed.append(release)
        self._present.discard(release)

    async def installed(self, *, namespace: str) -> set[str]:
        return set(self._present)


async def _workspace(admin_engine: AsyncEngine, *, runtime_status: str = "ready") -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_runtimes (workspace_id, status) VALUES (:ws, :status)"
                " ON CONFLICT (workspace_id) DO UPDATE SET status = EXCLUDED.status"
            ),
            {"ws": ws, "status": runtime_status},
        )
    return ws


async def _app(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    version: int = 1,
    status: str = "ready",
    digest: str | None = DIGEST,
    manifest: dict[str, Any] | None = None,
    app_id: str | None = None,
) -> str:
    """One App (or one further version of an existing one). Returns the app id."""
    app_id = app_id or str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO apps (id, workspace_id, slug, name, language)"
                " VALUES (:id, :ws, :slug, 'Pricing', 'python')"
                " ON CONFLICT (id) DO NOTHING"
            ),
            {"id": app_id, "ws": workspace_id, "slug": f"pricing-{app_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO app_versions (app_id, workspace_id, version, content_hash,"
                " manifest, entrypoints, status, image_digest)"
                " VALUES (:app, :ws, :version, :hash, CAST(:manifest AS jsonb),"
                " CAST(:entrypoints AS text[]), :status, :digest)"
            ),
            {
                "app": app_id,
                "ws": workspace_id,
                "version": version,
                "hash": uuid.uuid4().hex,
                "manifest": json.dumps(manifest or {"entrypoints": ["price_order"]}),
                "entrypoints": ["price_order"],
                "status": status,
                "digest": digest,
            },
        )
    return app_id


async def _pin(admin_engine: AsyncEngine, workspace_id: str, *, app_id: str, version: int) -> None:
    """A published flow with one App step pinned to `app@version`."""
    flow_id = str(uuid.uuid4())
    definition = {
        "nodes": [
            {
                "id": "step-1",
                "type": "tamtree.app",
                "params": {
                    "app_id": app_id,
                    "app_version": str(version),
                    "entrypoint": "price_order",
                },
            }
        ]
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, draft_definition)"
                " VALUES (:id, :ws, :name, '{}'::jsonb)"
            ),
            {"id": flow_id, "ws": workspace_id, "name": f"flow-{flow_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions (workspace_id, flow_id, version, definition)"
                " VALUES (:ws, :flow, 1, CAST(:definition AS jsonb))"
            ),
            {"ws": workspace_id, "flow": flow_id, "definition": json.dumps(definition)},
        )


async def _draft_pin(
    admin_engine: AsyncEngine, workspace_id: str, *, app_id: str, version: int
) -> None:
    """An unpublished flow whose *draft* has one App step pinned to `app@version`."""
    flow_id = str(uuid.uuid4())
    definition = {
        "nodes": [
            {
                "id": "step-1",
                "type": "tamtree.app",
                "params": {
                    "app_id": app_id,
                    "app_version": str(version),
                    "entrypoint": "price_order",
                },
            }
        ]
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, draft_definition)"
                " VALUES (:id, :ws, :name, CAST(:definition AS jsonb))"
            ),
            {
                "id": flow_id,
                "ws": workspace_id,
                "name": f"flow-{flow_id[:8]}",
                "definition": json.dumps(definition),
            },
        )


def _reconciler(
    engine: AsyncEngine, deployer: FakeDeployer | None, **overrides: Any
) -> PgAppDeploymentReconciler:
    return PgAppDeploymentReconciler(engine, settings=settings(**overrides), deployer=deployer)


def mine(deployer: FakeDeployer, workspace_id: str) -> list[AppDeploymentPlan]:
    """The plans for one workspace.

    The sweep is fleet-wide by design — it reads every workspace's runtime and
    pins on one tick — and these tests share a database with each other. So they
    assert on their own workspace's plans rather than on totals, the same way
    the image GC's tests read their own repository out of the keep-map.
    """
    return [plan for plan in deployer.ensured if plan.workspace_id == workspace_id]


# --- the name is the address ---------------------------------------------------


def test_the_release_name_matches_the_one_the_agent_dials() -> None:
    """Written three times across two repositories — here, in the chart's
    `_helpers.tpl`, and in the runtime repo's `app_target.py`, which is what the
    workspace pod actually dials. Asserted literally in all three, because a
    silent disagreement is an App that is never reachable and installs fine."""
    assert app_release_name("9d3a-0001", 3) == "app-9d3a-0001-v3"
    assert app_release_name("9d3a-0001", 3) != app_release_name("9d3a-0001", 4)


# --- what gets a pod -----------------------------------------------------------


async def test_a_version_a_flow_pins_gets_a_pod(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer).reconcile()

    (plan,) = mine(deployer, ws)
    assert plan.release == f"app-{app_id}-v1"
    assert plan.workspace_id == ws
    assert plan.namespace == "tamtree-runtimes"
    assert plan.image == f"registry.tamtree.svc:5000/{image_repository(ws, app_id)}@{DIGEST}"


async def test_the_pod_pulls_by_the_name_the_node_can_resolve(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The image is resolved by the **kubelet**, which is not a pod.

    Cluster DNS is not the node's resolver, so the in-cluster Service name
    BuildKit pushes to is a name the node cannot look up — `crictl pull` on a
    kind node answers *"server misbehaving"* and every App pod would be
    `ErrImagePull` forever. The kubelet shares the scanners' and the image GC's
    vantage, and takes the same fall back when one name serves both.
    """
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer()

    await _reconciler(
        engine_role_engine,
        deployer,
        TAMTREE_APP_BUILD_EXTERNAL_REGISTRY="registry.example.test:15000",
    ).reconcile()

    (plan,) = mine(deployer, ws)
    assert plan.image == f"registry.example.test:15000/{image_repository(ws, app_id)}@{DIGEST}"


async def test_another_workspaces_version_is_not_installed_here(admin_engine: AsyncEngine) -> None:
    """The fence holds even when RLS is not the thing holding it.

    Every sweep here is `for workspace: set_config(...); SELECT`, so a runtime
    role with `BYPASSRLS` — a superuser, the shape the boot check warns about
    and dev allows — turns each iteration into a fleet-wide query. Installing
    what comes back would give another tenant's App this workspace's limits,
    this workspace's egress port, and a NetworkPolicy naming this workspace.
    Driven with the admin engine because that *is* the bypassing role.
    """
    theirs = await _workspace(admin_engine)
    their_app = await _app(admin_engine, theirs)
    await _pin(admin_engine, theirs, app_id=their_app, version=1)
    mine_ws = await _workspace(admin_engine)
    my_app = await _app(admin_engine, mine_ws)
    await _pin(admin_engine, mine_ws, app_id=my_app, version=1)
    deployer = FakeDeployer()

    await _reconciler(admin_engine, deployer).reconcile()

    assert [plan.app_id for plan in mine(deployer, mine_ws)] == [my_app]
    assert [plan.app_id for plan in mine(deployer, theirs)] == [their_app]


async def test_a_version_nothing_pins_gets_no_pod(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Ready and built is not enough. An App with forty published versions has
    two or three anyone can still call, and paying for the other thirty-seven is
    what the pod count would otherwise mean."""
    ws = await _workspace(admin_engine)
    await _app(admin_engine, ws)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer).reconcile()

    assert mine(deployer, ws) == []


async def test_a_version_that_never_built_gets_no_pod(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Pinned but `pending` — the ordinary state for the minute between wiring
    an App node and Pipeline B finishing. There is no image to run, and the
    forwarding hop's "not running yet" is the right thing for a caller to see."""
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws, status="pending", digest=None)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer).reconcile()
    assert mine(deployer, ws) == []


async def test_each_pinned_version_of_one_app_gets_its_own_pod(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The whole shape of (a): a flow on v1 and a flow on v2 are two programs,
    and the pin is what makes v1 keep meaning v1."""
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws, version=1)
    await _app(admin_engine, ws, version=2, app_id=app_id)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    await _pin(admin_engine, ws, app_id=app_id, version=2)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer).reconcile()

    assert {plan.release for plan in mine(deployer, ws)} == {
        f"app-{app_id}-v1",
        f"app-{app_id}-v2",
    }


async def test_a_workspace_past_its_deployed_cap_keeps_published_pins_first(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """One draft naming N ready versions was N pods. Past the cap,
    what a published flow calls wins, then the newest drafts."""
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws, version=1)
    for version in (2, 3):
        await _app(admin_engine, ws, version=version, app_id=app_id)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    await _draft_pin(admin_engine, ws, app_id=app_id, version=2)
    await _draft_pin(admin_engine, ws, app_id=app_id, version=3)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer, TAMTREE_APP_DEPLOY_MAX_VERSIONS="2").reconcile()

    assert {plan.release for plan in mine(deployer, ws)} == {
        f"app-{app_id}-v1",
        f"app-{app_id}-v3",
    }


@pytest.mark.parametrize("status", ["requested", "provisioning", "failed", "unhealthy"])
async def test_a_workspace_with_no_usable_runtime_gets_no_app_pods(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, status: str
) -> None:
    """There is nowhere to put one yet, and the pin is not the problem."""
    ws = await _workspace(admin_engine, runtime_status=status)
    app_id = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer).reconcile()
    assert mine(deployer, ws) == []


async def test_a_sleeping_workspace_keeps_its_apps(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """A sleeping runtime still owns its Apps: waking it must not have to
    install them first, which is why this shares the status set that admits
    code rather than testing for `ready`."""
    ws = await _workspace(admin_engine, runtime_status="sleeping")
    app_id = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer).reconcile()
    assert len(mine(deployer, ws)) == 1


# --- convergence ---------------------------------------------------------------


async def test_a_release_nothing_pins_any_more_is_removed(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The other half of converging. A flow repinned from v1 to v2 leaves v1's
    pod running forever otherwise, and a workspace's Apps become a graveyard."""
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer(present={f"app-{app_id}-v1", "app-something-older-v9"})

    await _reconciler(engine_role_engine, deployer).reconcile()

    assert deployer.removed == ["app-something-older-v9"]


async def test_an_existing_release_is_reinstalled_rather_than_skipped(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`helm upgrade --install` is how a changed limit or a new egress port
    reaches a pod that already exists — skipping what is present would make the
    sweep converge on existence rather than on shape."""
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer(present={f"app-{app_id}-v1"})

    await _reconciler(engine_role_engine, deployer).reconcile()

    assert [plan.release for plan in mine(deployer, ws)] == [f"app-{app_id}-v1"]


async def test_one_app_that_will_not_install_does_not_abandon_the_others(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """A chart that fails for one workspace is not a reason to leave every other
    workspace's Apps unrolled — and the next tick tries the same desired set."""
    ws = await _workspace(admin_engine)
    first = await _app(admin_engine, ws)
    second = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=first, version=1)
    await _pin(admin_engine, ws, app_id=second, version=1)

    class HalfBroken(FakeDeployer):
        async def ensure(self, plan: AppDeploymentPlan) -> None:
            if plan.app_id == first:
                raise RuntimeError("helm upgrade failed: context deadline exceeded")
            await super().ensure(plan)

    deployer = HalfBroken()
    result = await _reconciler(engine_role_engine, deployer).reconcile()

    assert result.failed >= 1
    assert [plan.app_id for plan in mine(deployer, ws)] == [second]


# --- what the pod is told ------------------------------------------------------


async def test_a_manifests_hints_are_clamped_to_the_workspaces_ceiling(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Clamped at dispatch rather than refused at publish: a workspace's
    plan can change after a version is published, and a published version must
    not become unrunnable because someone downgraded a tier."""
    ws = await _workspace(admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE workspace_runtimes SET cpu_millis = 500, memory_mb = 512"
                " WHERE workspace_id = :ws"
            ),
            {"ws": ws},
        )
    app_id = await _app(
        admin_engine, ws, manifest={"entrypoints": ["price_order"], "cpu_millis": 8000}
    )
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer).reconcile()

    (plan,) = mine(deployer, ws)
    assert plan.cpu_millis == 500
    # No hint at all is the workspace's own limit, not a chart default.
    assert plan.memory_mb == 512


async def test_with_no_gateway_configured_the_pod_is_told_of_none(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Pointing a pod at a gateway nobody writes policy into would give it one
    permitted destination that refuses everything, which looks configured and
    is worse than the honest no-egress default."""
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer()

    await _reconciler(engine_role_engine, deployer).reconcile()

    (plan,) = mine(deployer, ws)
    assert plan.egress_host == ""
    assert plan.egress_port == 0


def test_the_gateway_values_are_set_together_or_not_at_all() -> None:
    """A host with no port opens the policy to the gateway's whole pod, which is
    every other tenant's listener — the port is not a detail of the address
    here, it is the half that makes the address a tenant boundary."""
    plan = AppDeploymentPlan(
        workspace_id="ws",
        namespace="ns",
        app_id="app",
        version=1,
        app_slug="pricing",
        image=f"registry/x@{DIGEST}",
        cpu_millis=500,
        memory_mb=512,
        idle_gc_seconds=900,
        egress_host="gw.tamtree",
        egress_port=0,
    )
    assert HelmAppDeployer._egress_values(plan) == {}


# --- boot ----------------------------------------------------------------------


def test_no_deployer_is_built_when_the_deployment_configures_no_chart(
    engine_role_engine: AsyncEngine,
) -> None:
    """A real deployment — self-host, a dev box, the CLI runner — and expressed
    as a missing component so it cannot be called by mistake."""
    reconciler = build_app_deployment_reconciler(
        engine_role_engine, settings=settings(TAMTREE_APP_RUNTIME_APP_CHART="")
    )
    assert reconciler._deployer is None


async def test_a_deployment_with_no_deployer_sweeps_to_nothing(
    engine_role_engine: AsyncEngine,
) -> None:
    result = await _reconciler(engine_role_engine, None).reconcile()

    assert (result.installed, result.removed, result.failed) == (0, 0, 0)


async def test_with_no_registry_configured_nothing_is_deployed(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """No registry means no images were built, so there is nothing to run — the
    build reconciler refuses on the same condition."""
    ws = await _workspace(admin_engine)
    app_id = await _app(admin_engine, ws)
    await _pin(admin_engine, ws, app_id=app_id, version=1)
    deployer = FakeDeployer()

    result = await _reconciler(
        engine_role_engine, deployer, TAMTREE_APP_BUILD_REGISTRY=""
    ).reconcile()

    assert result.installed == 0
    assert deployer.ensured == []


@pytest.mark.parametrize("runtime_class", ["gvisor", ""])
async def test_an_app_pod_is_installed_with_the_deployments_runtime_class(
    monkeypatch: pytest.MonkeyPatch, runtime_class: str
) -> None:
    """The same value the workspace runtime's provisioner installs with, from
    the same setting. An App runs the same tenant's code as the runtime pod
    beside it, so the two postures can never be allowed to drift apart — and a
    chart default taken by only one of them is how they would."""
    recorded: list[list[str]] = []

    async def fake_run(args: list[str], *, helm_bin: str, timeout_s: float) -> None:
        recorded.append(args)

    monkeypatch.setattr("tamtree_server.apps.deployments.run_helm", fake_run)

    await HelmAppDeployer("/charts/app-runtime", runtime_class=runtime_class).ensure(
        AppDeploymentPlan(
            workspace_id="ws",
            namespace="tamtree-runtimes",
            app_id="app",
            version=1,
            app_slug="pricing",
            image=f"registry/x@{DIGEST}",
            cpu_millis=500,
            memory_mb=512,
            idle_gc_seconds=900,
            egress_host="gw.tamtree",
            egress_port=15001,
        )
    )

    assert [f"isolation.runtimeClass={runtime_class}"] == [
        value for value in recorded[0] if value.startswith("isolation.runtimeClass=")
    ]


def test_the_deployment_setting_reaches_the_app_deployer_at_boot(
    engine_role_engine: AsyncEngine,
) -> None:
    reconciler = build_app_deployment_reconciler(
        engine_role_engine, settings=settings(TAMTREE_APP_RUNTIME_RUNTIME_CLASS="")
    )
    deployer = reconciler._deployer
    assert isinstance(deployer, HelmAppDeployer)
    assert deployer._runtime_class == ""

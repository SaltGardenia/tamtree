"""The egress gateway's control plane (batch 5 part 3).

Batch 5 part 2 proved the mechanism on a real cluster: a shared Envoy, a
listener per workspace, and the listener's port as the tenant's identity because
it is the one thing about the caller that tenant code cannot forge. These tests
are about the half that decides *what goes in it* — where the ports come from,
where the allowlists come from, and when the cluster is asked to change.

Two properties carry the security of the whole arrangement and are tested first:

* **a port is never reissued.** Handing workspace B the port workspace A used
  hands B's allowlist to A's still-terminating pod, which is the identity forgery
  the port-as-identity design exists to make impossible.
* **the allowlist is the admin's policy, not the flow author's.** It is read from
  `code_egress_policies` — the bound an admin sets and every Code step is
  already checked against — so a step cannot widen its tenant's egress by naming
  a new hostname.

The database tests run against a real Postgres, as `tamtree_engine` where the
reconciler runs, so the column grants are part of what is under test.
"""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.apps.runtime import load_runtime
from tamtree_server.apps.runtime_egress import (
    GATEWAY_RELEASE,
    EgressGatewayPlan,
    EgressWorkspace,
    HelmEgressGatewayProvisioner,
    PgEgressGatewayReconciler,
    build_egress_gateway_reconciler,
    gateway_host,
    load_workspace_allowlist,
)
from tamtree_server.platform.settings import Settings


class FakeGateway:
    """A cluster that accepts policy, and remembers every version of it."""

    def __init__(self, *, fails: int = 0) -> None:
        self.applied: list[EgressGatewayPlan] = []
        self._fails = fails

    async def apply(self, plan: EgressGatewayPlan) -> None:
        if self._fails:
            self._fails -= 1
            raise RuntimeError("helm upgrade failed: timed out waiting for the condition")
        self.applied.append(plan)


def settings(**overrides: Any) -> Settings:
    return Settings(
        **{
            "TAMTREE_APP_RUNTIME_NAMESPACE": "tamtree-runtimes",
            "TAMTREE_APP_RUNTIME_CONTROL_PLANE_NAMESPACE": "tamtree",
            **overrides,
        }
    )


async def _workspace(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _runtime(admin_engine: AsyncEngine, workspace_id: str, **columns: Any) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text("INSERT INTO workspace_runtimes (workspace_id, status) VALUES (:ws, :status)"),
            {"ws": workspace_id, "status": columns.get("status", "requested")},
        )


async def _policy(admin_engine: AsyncEngine, workspace_id: str, hosts: list[str]) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO code_egress_policies (workspace_id, allowed_hosts, allow_full)"
                " VALUES (:ws, :hosts, false)"
                " ON CONFLICT (workspace_id) DO UPDATE SET allowed_hosts = EXCLUDED.allowed_hosts"
            ),
            {"ws": workspace_id, "hosts": hosts},
        )


async def _release(admin_engine: AsyncEngine, workspace_id: str) -> None:
    """What the reconciler does when a runtime finishes deprovisioning: the row
    goes, and with it every trace of the workspace's port."""
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text("DELETE FROM workspace_runtimes WHERE workspace_id = :ws"), {"ws": workspace_id}
        )


async def _port(engine: AsyncEngine, workspace_id: str) -> int:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        runtime = await load_runtime(conn, workspace_id)
    assert runtime is not None
    return runtime.egress_port


def _reconciler(
    engine: AsyncEngine, gateway: FakeGateway, **overrides: Any
) -> PgEgressGatewayReconciler:
    return PgEgressGatewayReconciler(engine, gateway, settings=settings(**overrides))


# --- the port -----------------------------------------------------------------


async def test_every_workspace_gets_its_own_port(admin_engine: AsyncEngine) -> None:
    ws_a = await _workspace(admin_engine)
    ws_b = await _workspace(admin_engine)
    await _runtime(admin_engine, ws_a)
    await _runtime(admin_engine, ws_b)

    assert await _port(admin_engine, ws_a) != await _port(admin_engine, ws_b)


async def test_a_released_port_is_never_handed_to_another_workspace(
    admin_engine: AsyncEngine,
) -> None:
    """The property the whole port-as-identity design rests on. Workspace A's
    pod may still be terminating when its row is deleted; if B were then given
    A's port, A's egress would arrive at B's listener and be judged by B's
    allowlist. Monotonic allocation makes that unreachable by construction
    rather than by getting the teardown order right."""
    ws_a = await _workspace(admin_engine)
    await _runtime(admin_engine, ws_a)
    released = await _port(admin_engine, ws_a)
    await _release(admin_engine, ws_a)

    ws_b = await _workspace(admin_engine)
    await _runtime(admin_engine, ws_b)

    assert await _port(admin_engine, ws_b) != released
    assert await _port(admin_engine, ws_b) > released


async def test_a_workspace_reprovisioning_keeps_the_port_it_had(
    admin_engine: AsyncEngine,
) -> None:
    """A failed runtime asked for again is an upsert, not a new row, so the
    workspace's identity at the gateway survives the retry — otherwise every
    failed provision would roll the gateway's whole config."""
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws, status="failed")
    first = await _port(admin_engine, ws)

    async with admin_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        await conn.execute(
            text(
                "INSERT INTO workspace_runtimes (workspace_id, status) VALUES (:ws, 'requested')"
                " ON CONFLICT (workspace_id) DO UPDATE SET status = EXCLUDED.status"
            ),
            {"ws": ws},
        )

    assert await _port(admin_engine, ws) == first


async def test_two_workspaces_cannot_be_forced_onto_one_port(
    admin_engine: AsyncEngine,
) -> None:
    """The sequence makes collisions impossible; the unique index makes them
    impossible to write by hand either. Two listeners on one port render without
    complaint and silently merge two tenants' allowlists, so this is caught in
    the database rather than in the chart."""
    ws_a = await _workspace(admin_engine)
    ws_b = await _workspace(admin_engine)
    await _runtime(admin_engine, ws_a)
    await _runtime(admin_engine, ws_b)
    taken = await _port(admin_engine, ws_a)

    with pytest.raises(Exception, match="egress_port"):
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_b}
            )
            await conn.execute(
                text("UPDATE workspace_runtimes SET egress_port = :port WHERE workspace_id = :ws"),
                {"ws": ws_b, "port": taken},
            )


async def test_the_reconciler_role_cannot_move_a_workspace_to_another_port(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`egress_port` is deliberately absent from the engine's column-scoped
    grant. The reconciler renders the gateway from it and installs the pod's
    NetworkPolicy from it; a reconciler that could also *change* it could hand a
    tenant a different identity to make its own apply succeed."""
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws)

    with pytest.raises(Exception, match=r"permission denied|egress_port"):
        async with engine_role_engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
            await conn.execute(
                text("UPDATE workspace_runtimes SET egress_port = 20000 WHERE workspace_id = :ws"),
                {"ws": ws},
            )


# --- the policy ---------------------------------------------------------------


async def test_the_allowlist_is_the_workspace_admin_policy(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws)
    await _policy(admin_engine, ws, ["api.example.com", "githubusercontent.com"])
    gateway = FakeGateway()

    await _reconciler(engine_role_engine, gateway).reconcile_egress()

    entry = next(w for w in gateway.applied[0].workspaces if w.id == ws)
    assert entry.allowlist == ("api.example.com", "githubusercontent.com")
    assert entry.port == await _port(admin_engine, ws)


async def test_a_non_public_host_saved_before_the_check_is_not_rendered(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """A row written before the save-time check stops reaching the
    gateway without anyone re-saving it."""
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws)
    await _policy(admin_engine, ws, ["api.example.com", "svc.cluster.local", "10.0.0.5"])
    gateway = FakeGateway()

    await _reconciler(engine_role_engine, gateway).reconcile_egress()

    entry = next(w for w in gateway.applied[0].workspaces if w.id == ws)
    assert entry.allowlist == ("api.example.com",)


async def test_the_allowlist_is_read_for_its_own_workspace_only(
    admin_engine: AsyncEngine,
) -> None:
    """Under a role that bypasses RLS (the admin engine here), the read
    still answers this workspace's list and not an arbitrary other one's."""
    other = await _workspace(admin_engine)
    await _policy(admin_engine, other, ["other.example.com"])
    ws = await _workspace(admin_engine)
    async with admin_engine.begin() as conn:
        assert await load_workspace_allowlist(conn, ws) == ()


async def test_a_workspace_with_no_policy_gets_an_empty_allowlist(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The one place the two tiers genuinely differ. No policy row reads as
    *unrestricted* in the subprocess sandbox; the gateway cannot express that,
    because a gateway is an allowlist. It renders the safe end of the ambiguity
    and the admin surface says which one this workspace is in."""
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws)
    gateway = FakeGateway()

    await _reconciler(engine_role_engine, gateway).reconcile_egress()

    assert next(w for w in gateway.applied[0].workspaces if w.id == ws).allowlist == ()


async def test_a_workspace_with_no_runtime_gets_no_listener(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws_with = await _workspace(admin_engine)
    ws_without = await _workspace(admin_engine)
    await _runtime(admin_engine, ws_with)
    await _policy(admin_engine, ws_without, ["example.com"])
    gateway = FakeGateway()

    await _reconciler(engine_role_engine, gateway).reconcile_egress()

    listeners = {w.id for w in gateway.applied[0].workspaces}
    assert ws_with in listeners
    assert ws_without not in listeners


async def test_an_unhealthy_runtime_keeps_its_listener(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The listener set is a pure function of "this workspace has a runtime".
    Trimming it to the healthy ones would pull a deprovisioning pod's egress out
    from under an in-flight step, and race a waking pod's first request against
    the next apply — for a few lines of config that enforce the same policy
    either way."""
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws, status="unhealthy")
    gateway = FakeGateway()

    await _reconciler(engine_role_engine, gateway).reconcile_egress()

    assert ws in {w.id for w in gateway.applied[0].workspaces}


# --- when the cluster is asked to change --------------------------------------


async def test_an_unchanged_policy_does_not_roll_the_gateway(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Every apply rolls a pod that sits on every tenant's egress path — the
    chart's `checksum/config` annotation makes sure of it, because Envoy reads
    the allowlist at boot. So a steady fleet must cost the cluster nothing."""
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws)
    await _policy(admin_engine, ws, ["example.com"])
    gateway = FakeGateway()
    reconciler = _reconciler(engine_role_engine, gateway)

    first = await reconciler.reconcile_egress()
    second = await reconciler.reconcile_egress()

    assert (first.applied, second.applied) == (True, False)
    assert len(gateway.applied) == 1
    assert second.workspaces == first.workspaces


async def test_revoking_a_host_is_applied(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws)
    await _policy(admin_engine, ws, ["example.com", "iana.org"])
    gateway = FakeGateway()
    reconciler = _reconciler(engine_role_engine, gateway)
    await reconciler.reconcile_egress()

    await _policy(admin_engine, ws, ["example.com"])
    result = await reconciler.reconcile_egress()

    assert result.applied is True
    entry = next(w for w in gateway.applied[-1].workspaces if w.id == ws)
    assert entry.allowlist == ("example.com",)


async def test_a_failed_apply_is_retried_next_tick(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The fingerprint is recorded *after* a successful apply, so a cluster that
    refused one is asked again rather than the control plane believing a policy
    landed that never did."""
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws)
    gateway = FakeGateway(fails=1)
    reconciler = _reconciler(engine_role_engine, gateway)

    with pytest.raises(RuntimeError):
        await reconciler.reconcile_egress()
    result = await reconciler.reconcile_egress()

    assert result.applied is True
    assert len(gateway.applied) == 1


async def test_the_plan_is_ordered_so_a_steady_fleet_has_one_fingerprint(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`workspaces` comes back from an unordered scan. Rendered in whatever
    order it arrived, the fingerprint would differ every tick and the gateway
    would roll every minute for no change at all."""
    for _ in range(4):
        await _runtime(admin_engine, await _workspace(admin_engine))
    reconciler = _reconciler(engine_role_engine, FakeGateway())

    ports = [ws.port for ws in (await reconciler.plan()).workspaces]

    assert ports == sorted(ports)
    assert (await reconciler.plan()).fingerprint == (await reconciler.plan()).fingerprint


# --- what actually reaches helm -----------------------------------------------


async def test_the_allowlist_goes_over_as_json_not_as_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`helm --set` treats a dot as a path separator *even inside braces*, so an
    allowlist passed that way silently loses its hostnames — the workspace gets
    a shorter list than it was given, with no error at the point the mistake is
    made. Found on a cluster in batch 5 part 2 by a cell that expected a 503 and
    got a 403."""
    recorded: list[list[str]] = []

    async def fake_run(args: list[str], *, helm_bin: str, timeout_s: float) -> None:
        recorded.append(args)

    monkeypatch.setattr("tamtree_server.apps.runtime_reconciler.run_helm", fake_run)
    provisioner = HelmEgressGatewayProvisioner(
        "charts/egress-gateway", namespace="tamtree", runtime_namespace="tamtree-runtimes"
    )

    await provisioner.apply(
        EgressGatewayPlan(
            workspaces=(EgressWorkspace(id="ws-1", port=15001, allowlist=("iana.org",)),)
        )
    )

    args = recorded[0]
    assert args[:3] == ["upgrade", "--install", GATEWAY_RELEASE]
    assert "--set-json" in args
    payload = json.loads(args[args.index("--set-json") + 1].split("=", 1)[1])
    assert payload == [{"id": "ws-1", "port": 15001, "allowlist": ["iana.org"]}]
    assert "runtimeNamespace=tamtree-runtimes" in args


def test_the_gateway_address_is_derived_not_configured() -> None:
    """Two settings that have to agree are two settings that eventually do not —
    the same reasoning as `runtime_endpoint`. The chart names the Service, so
    the control plane can compute where it answers."""
    assert gateway_host(namespace="tamtree") == "tamtree-egress.tamtree.svc.cluster.local"


def test_a_deployment_with_no_gateway_chart_builds_no_reconciler(
    admin_engine: AsyncEngine,
) -> None:
    """Self-host, Compose and `kind`. An absent reconciler cannot apply a policy
    by mistake, and the tenant pods installed alongside it get the chart's own
    default: egress is DNS and nothing else."""
    assert build_egress_gateway_reconciler(admin_engine, settings=settings()) is None
    assert (
        build_egress_gateway_reconciler(
            admin_engine,
            settings=settings(TAMTREE_APP_RUNTIME_EGRESS_CHART="charts/egress-gateway"),
        )
        is not None
    )

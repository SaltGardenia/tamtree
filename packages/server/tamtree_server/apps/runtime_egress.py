"""The egress gateway's control plane (external-runtime batch 5 part 3).

Batch 5 part 2 built the mechanism: a platform-side Envoy in the control-plane
namespace, one listener per workspace, the listener's port serving as the
tenant's identity because it is the only thing about the caller that tenant code
cannot forge. What it did not build was anything that *decides* the policy — the
chart took `workspaces: [{id, port, allowlist}]` as values and a human typed
them. This module is the thing that types them.

Three facts, and the whole module is the plumbing between them:

* **which workspaces have a runtime** — a row in `workspace_runtimes`;
* **each one's port** — `workspace_runtimes.egress_port`, allocated by a
  sequence at insert and never reissued (migration 1787864660);
* **each one's allowlist** — `code_egress_policies.allowed_hosts`, the workspace
  egress bound already gave admins a surface to set.

**The allowlist is not invented here, and that is the point.** The obvious
alternative — collect the hosts named by the workspace's Code steps and open
those — would make the egress policy something any flow author widens by typing
a hostname into a step. `code_egress_policies` is the bound an *admin* sets and
that every step is already checked against at save time (`code_egress.py`), so
rendering it into the gateway means the same list governs both tiers, set in
one place, audited once.

**An unbounded policy renders as an empty allowlist**, deliberately. A workspace
with no policy row is "unrestricted" in the subprocess tier, and the gateway has
no way to express that: it *is* an allowlist. So such a workspace gets a
listener with no permitted hosts, and its steps get a 403 naming the empty list
rather than a connection that hangs until the step's timeout. That is a real
behaviour difference between the tiers and the App Runtime panel says so
(`app_runtime_api.py`) rather than leaving it to be discovered. The same applies
to a step asking for `network: full`: there is no "full" behind this gateway,
and the workspace's allowlist is what it gets.

**Why a listener for every runtime row, including the unhealthy ones.** The set
is a pure function of "this workspace has a runtime", with no state machine of
its own. Trimming it to the `ready` ones would mean a waking pod's first request
racing the gateway's next apply, and a deprovisioning pod finishing its in-flight
step with its egress pulled out from under it — both for the sake of a listener
that costs a few lines of config and enforces the same policy either way.

**Applying is rate-limited by the tick, and it needs to be.** The gateway
Deployment carries a `checksum/config` annotation, so any change to any
workspace's allowlist rolls the pod — which is on the path of *every* tenant's
egress. Reconciling on the sweep's cadence, and only when the rendered plan
actually differs from the last one applied, is what keeps one admin editing
their allowlist from rolling the fleet's gateway once per keystroke.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.models import EgressGatewayResult
from tamtree_kernel.egress_hosts import non_public_host_reason

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.settings import Settings

__all__ = [
    "GATEWAY_RELEASE",
    "EgressGatewayPlan",
    "EgressGatewayProvisioner",
    "EgressWorkspace",
    "HelmEgressGatewayProvisioner",
    "PgEgressGatewayReconciler",
    "build_egress_gateway_reconciler",
    "gateway_host",
]

logger = logging.getLogger("tamtree.app_runtime")

#: The gateway's Helm release, and — because the chart's `egress-gateway.name`
#: helper is a constant rather than a fullname template — also its Service name.
#: One deployment-wide release, not one per workspace: the point of a gateway is
#: that it is shared, and the tenant boundary inside it is the listener.
GATEWAY_RELEASE = "tamtree-egress"


def gateway_host(*, namespace: str) -> str:
    """Where a tenant runtime dials the gateway. Derived from the release name
    and the control-plane namespace rather than configured, for the same reason
    `runtime_endpoint` is derived: two settings that must agree are two settings
    that eventually do not."""
    return f"{GATEWAY_RELEASE}.{namespace}.svc.cluster.local"


@dataclass(frozen=True)
class EgressWorkspace:
    """One tenant's line in the gateway's policy: who, on which port, allowed
    where. The three values the chart's `workspaces` list takes, and nothing
    else — the gateway is told no more about a tenant than the policy needs."""

    id: str
    port: int
    allowlist: tuple[str, ...]

    def as_values(self) -> dict[str, Any]:
        return {"id": self.id, "port": self.port, "allowlist": list(self.allowlist)}


@dataclass(frozen=True)
class EgressGatewayPlan:
    """The whole gateway's desired policy — every workspace with a runtime.

    Ordered by port, which is both stable and meaningful: the ports are handed
    out monotonically, so this is oldest-runtime-first and a diff between two
    plans reads as "what changed" rather than as a reshuffle. Ordering matters
    because `fingerprint` is what decides whether to apply, and a set rendered in
    a different order each tick would roll the gateway every minute.
    """

    workspaces: tuple[EgressWorkspace, ...]

    @property
    def fingerprint(self) -> str:
        """This policy's identity. Compared against the last applied one to
        decide whether the cluster is asked to do anything at all — see the
        module docstring on why an unnecessary apply is not free here."""
        payload = json.dumps([ws.as_values() for ws in self.workspaces], sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def as_values(self) -> list[dict[str, Any]]:
        return [ws.as_values() for ws in self.workspaces]


@runtime_checkable
class EgressGatewayProvisioner(Protocol):
    """Makes the gateway match the plan. One verb: the release is installed or
    upgraded, and there is no `remove` — a deployment that stops wanting a
    gateway wants its tenants' egress gone with it, which is an operator act and
    not something a reconciler should reach for on an empty scan."""

    async def apply(self, plan: EgressGatewayPlan) -> None: ...


class HelmEgressGatewayProvisioner:
    """`helm upgrade --install`, the whole policy in one `--set-json`.

    **`--set-json`, never `--set`.** Helm's `--set` parser treats a dot as a path
    separator *even inside braces*, so an allowlist passed that way loses its
    hostnames silently: `{iana.org,example.com}` becomes something else entirely
    and the workspace quietly gets a shorter allowlist than it was given. That
    cost a cluster-run debugging session in batch 5 part 2 — a cell that expected
    a 503 and got a 403 — and it is a mistake with no symptom at the point it is
    made, which is why the whole list goes over as JSON.
    """

    def __init__(
        self,
        chart: str,
        *,
        namespace: str,
        runtime_namespace: str,
        helm_bin: str = "helm",
        timeout_s: float = 60.0,
    ) -> None:
        self._chart = chart
        self._namespace = namespace
        # Which namespace the gateway's own NetworkPolicy admits callers from.
        # The same setting the runtime chart installs into, because "the pods
        # allowed to dial the gateway" and "the pods this control plane creates"
        # have to be one set — a gateway reachable from anywhere else is an open
        # proxy with a nice name.
        self._runtime_namespace = runtime_namespace
        self._helm = helm_bin
        self._timeout_s = timeout_s

    async def apply(self, plan: EgressGatewayPlan) -> None:
        # Imported here rather than at module scope so this module costs the API
        # process nothing: the admin surface reads the same tables and never
        # shells a helm.
        from tamtree_server.apps.runtime_reconciler import run_helm

        await run_helm(
            [
                "upgrade",
                "--install",
                GATEWAY_RELEASE,
                self._chart,
                "--namespace",
                self._namespace,
                "--create-namespace",
                # `--atomic` for the same reason the runtime chart uses it, with
                # more at stake: a partial apply here is a gateway holding some
                # tenants' policy and not others'. Rolling back leaves every
                # tenant on the last policy that rendered.
                "--atomic",
                "--wait",
                f"--timeout={int(self._timeout_s)}s",
                "--set",
                f"runtimeNamespace={self._runtime_namespace}",
                "--set-json",
                f"workspaces={json.dumps(plan.as_values())}",
            ],
            helm_bin=self._helm,
            timeout_s=self._timeout_s,
        )


class PgEgressGatewayReconciler:
    """Read the fleet's policy, render it, apply it when it changed.

    Runs once per sweep tick, before the per-workspace fan-out. Order matters in
    one direction only: a workspace whose runtime is being installed this tick
    should find its listener already there, because the pod may start making
    requests the moment it is up. The reverse — a listener for a workspace whose
    pod is not yet running — costs nothing at all.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        provisioner: EgressGatewayProvisioner,
        *,
        settings: Settings | None = None,
    ) -> None:
        self._engine = engine
        self._provisioner = provisioner
        self._settings = settings or Settings()
        #: The last policy this process applied. In memory, and that is the
        #: right place for it: it exists to suppress redundant applies, and the
        #: cost of losing it — a worker restart, a second worker — is one extra
        #: idempotent `helm upgrade`, not a wrong policy. Persisting it would
        #: mean a row that can disagree with the cluster, which is a worse
        #: failure than the one it prevents.
        self._applied: str | None = None

    async def plan(self) -> EgressGatewayPlan:
        """Every workspace with a runtime, its port, and its egress bound.

        Both tables carry FORCE RLS, so this is the sweep's usual shape: one
        transaction, `app.workspace_id` set per workspace, a primary-key lookup
        each. `workspaces` is the tenant root and carries no policy of its own,
        which is what makes enumerating it the one cross-workspace read allowed
        here.
        """
        workspaces: list[EgressWorkspace] = []
        async with self._engine.begin() as conn:
            for workspace_id in await _workspace_ids(conn):
                await set_tenant(conn, workspace_id)
                row = (
                    await conn.execute(
                        text("SELECT egress_port FROM workspace_runtimes WHERE workspace_id = :ws"),
                        {"ws": workspace_id},
                    )
                ).first()
                if row is None:
                    continue
                workspaces.append(
                    EgressWorkspace(
                        id=workspace_id,
                        port=int(row.egress_port),
                        allowlist=await load_workspace_allowlist(conn, workspace_id),
                    )
                )
        workspaces.sort(key=lambda ws: ws.port)
        return EgressGatewayPlan(workspaces=tuple(workspaces))

    async def reconcile_egress(self) -> EgressGatewayResult:
        plan = await self.plan()
        fingerprint = plan.fingerprint
        if fingerprint == self._applied:
            return EgressGatewayResult(workspaces=len(plan.workspaces), applied=False)
        await self._provisioner.apply(plan)
        self._applied = fingerprint
        logger.info(
            "egress gateway policy applied for %d workspace(s) (%s)",
            len(plan.workspaces),
            fingerprint[:12],
        )
        return EgressGatewayResult(workspaces=len(plan.workspaces), applied=True)


async def _workspace_ids(conn: AsyncConnection) -> list[str]:
    rows = (await conn.execute(text("SELECT id FROM workspaces"))).all()
    return [str(row.id) for row in rows]


async def load_workspace_allowlist(conn: AsyncConnection, workspace_id: str) -> tuple[str, ...]:
    """This workspace's egress bound as the gateway renders it, on an already
    workspace-scoped connection.

    Filtered by `workspace_id` as well as by RLS: under a runtime role
    with `BYPASSRLS` — dev's default, and an observed incident — RLS alone would
    hand every workspace an arbitrary other workspace's list. Same fence as
    `app_builds.in_scope`.

    Empty means "may reach nothing", both when there is no policy row and when
    the row sets no host bound. Those are the *same* answer here and a different
    one in the subprocess tier, where both read as unrestricted — the gateway
    cannot express unrestricted, so it expresses the safe end of the ambiguity
    and the admin surface explains which one this workspace is in.
    """
    row = (
        await conn.execute(
            text("SELECT allowed_hosts FROM code_egress_policies WHERE workspace_id = :ws"),
            {"ws": workspace_id},
        )
    ).first()
    if row is None:
        return ()
    # Normalised the same way `check_egress` compares them, so a host the policy
    # permits is written in the form the gateway matches against. Two dialects
    # over one user-facing field is how a step comes to pass the save-time check
    # and be refused at run time with nothing to explain the difference.
    #
    # A non-public name is dropped here as well as refused at save, so a
    # row written before the save-time check stops reaching the gateway without
    # anyone having to re-save it.
    hosts = (host.strip().lower() for host in (row.allowed_hosts or []))
    return tuple(host for host in hosts if host and non_public_host_reason(host) is None)


def build_egress_gateway_reconciler(
    engine: AsyncEngine, *, settings: Settings
) -> PgEgressGatewayReconciler | None:
    """The sweep's gateway half, or `None` where this deployment has no gateway.

    `None` is the self-host, Compose and `kind` shape: a runtime whose chart was
    installed without `egress.gateway.host` has DNS-only egress, which is the
    safe direction to be wrong in and exactly what the workspace-runtime chart
    documents as its default. An absent reconciler cannot apply a policy by
    mistake, which is the same reason the runtime provisioner is absent rather
    than flagged off.
    """
    chart = (settings.app_runtime_egress_chart or "").strip()
    if not chart:
        return None
    provisioner = HelmEgressGatewayProvisioner(
        chart,
        namespace=settings.app_runtime_control_plane_namespace,
        runtime_namespace=settings.app_runtime_namespace,
        helm_bin=settings.app_runtime_helm_bin,
    )
    return PgEgressGatewayReconciler(engine, provisioner, settings=settings)

"""One Deployment per pinned App version (batch 6).

Pipeline B builds a published version into an image; this is what makes that
image *run*. The runtime design asked how, given that a workspace has one runtime pod and
many Apps, and the answer was **(a)**: each pinned version gets a Deployment of
its own, and the workspace's runtime pod forwards `AppRef` executions to it. The
App image is already a runnable agent, so the second hop needs no new container
contract — and the pod count that buys is why `sleeping` matters here more than
it does for the workspace pod.

**What gets a pod is what a flow still pins.** Not every ready version: an App
with forty published versions has two or three anyone can still reach, and
running the other thirty-seven would be paying for history. The set is the same
one the image GC keeps — `app_versions` a saved flow or a draft names — so
"there is an image" and "there is a pod" cannot answer differently. A version
whose image is gone is a version nothing dials, and both facts come from one
query.

**The name is the contract.** `app-<app_id>-v<version>` is composed here, in the
`app-runtime` chart's `_helpers.tpl`, and again in the runtime repo's
`app_target.py`, which is what the workspace pod actually dials. Three
statements of one string across two repositories that cannot import each other,
so all three assert it literally in their tests. Getting it wrong installs
cleanly and tells a publisher their App is not running, forever.

**Convergence, not events.** The sweep computes the desired set and makes the
cluster match: releases that should exist are installed (which is idempotent),
releases that should not are removed. A missed tick, a duplicated tick and a
worker that died mid-sweep all converge on the next one, which is the only
property that makes this safe to run beside a build queue.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.models import AppDeploymentReconcileResult

from tamtree_server.apps.builds import (
    image_repository,
    in_scope,
    pinned_app_versions_by_source,
)
from tamtree_server.apps.core import STATUS_READY
from tamtree_server.apps.runtime_egress import gateway_host
from tamtree_server.apps.runtime_reconciler import admits_work, run_helm
from tamtree_server.db.tenant import set_tenant

if TYPE_CHECKING:
    from tamtree_server.platform.settings import Settings

logger = logging.getLogger(__name__)

__all__ = [
    "AppDeployer",
    "AppDeploymentPlan",
    "HelmAppDeployer",
    "PgAppDeploymentReconciler",
    "app_release_name",
    "build_app_deployment_reconciler",
]


def app_release_name(app_id: str, version: int | str) -> str:
    """`app-<app_id>-v<version>` — the release, the Service, and the address.

    Derived rather than stored, so a row and its cluster objects cannot drift.
    **Written three times across two repositories** (see the module docstring);
    each copy asserts it literally, because neither repo imports the other and a
    silent disagreement here is an App that is never reachable.
    """
    return f"app-{app_id}-v{version}"


@dataclass(frozen=True)
class AppDeploymentPlan:
    """The desired shape of one pinned version's pod.

    Everything is control-plane state, and the pod is told its own limits and
    nothing about anyone else's — the same rule `RuntimePlan` follows, for the
    same reason.
    """

    workspace_id: str
    namespace: str
    app_id: str
    version: int
    app_slug: str
    #: The App image, pinned by digest. The chart refuses a tag: Pipeline B
    #: recorded a digest before this plan could be built, so a tag would mean a
    #: rollback that rebuilds rather than re-points.
    image: str
    cpu_millis: int
    memory_mb: int
    idle_gc_seconds: int
    #: The workspace's egress gateway, exactly as the runtime pod gets it. An
    #: App with no route out where a Code step has one would be a difference
    #: between the two node types that nothing in the product promises.
    egress_host: str = ""
    egress_port: int = 0
    egress_namespace: str = ""

    @property
    def release(self) -> str:
        return app_release_name(self.app_id, self.version)


@runtime_checkable
class AppDeployer(Protocol):
    """The seam with the cluster. A deployment is either there in the shape the
    plan describes, or it is not there at all."""

    async def ensure(self, plan: AppDeploymentPlan) -> None: ...

    async def remove(self, release: str, *, namespace: str) -> None: ...

    async def installed(self, *, namespace: str) -> set[str]: ...


class HelmAppDeployer:
    """`helm upgrade --install` per pinned version, one release each.

    The same shape — and the same reasoning — as `HelmRuntimeProvisioner`: the
    chart is the artifact the runtime repository versions and signs, so
    installing it any other way would mean the control plane maintaining a
    second, unversioned description of the same pod. The two would disagree
    exactly once, in production, about something like `runtimeClassName`.
    """

    def __init__(
        self,
        chart: str,
        *,
        helm_bin: str = "helm",
        timeout_s: float = 45.0,
        runtime_class: str = "gvisor",
        extra_values: dict[str, str] | None = None,
    ) -> None:
        self._chart = chart
        self._helm = helm_bin
        self._timeout_s = timeout_s
        # The same `TAMTREE_APP_RUNTIME_RUNTIME_CLASS` the workspace runtime's
        # provisioner installs with, and deliberately not a second setting: an
        # App runs the same tenant's code as the runtime pod beside it, so the
        # two posture values can never be allowed to drift apart.
        self._runtime_class = runtime_class
        self._extra_values = dict(extra_values or {})

    async def ensure(self, plan: AppDeploymentPlan) -> None:
        values = {
            "workspace.id": plan.workspace_id,
            "app.id": plan.app_id,
            "app.version": str(plan.version),
            "app.slug": plan.app_slug,
            "image.reference": plan.image,
            "resources.cpuMillis": str(plan.cpu_millis),
            "resources.memoryMb": str(plan.memory_mb),
            "idleGcSeconds": str(plan.idle_gc_seconds),
            "isolation.runtimeClass": self._runtime_class,
            **self._egress_values(plan),
            **self._extra_values,
        }
        args = [
            "upgrade",
            "--install",
            plan.release,
            self._chart,
            "--namespace",
            plan.namespace,
            "--create-namespace",
            # `--atomic` for the reason the runtime's install has it: a partial
            # apply could leave a pod running without the NetworkPolicy that
            # arrived after it, and that policy is what makes the forwarding
            # hop's plaintext defensible.
            "--atomic",
            "--wait",
            f"--timeout={int(self._timeout_s)}s",
        ]
        for key, value in values.items():
            args += ["--set", f"{key}={value}"]
        await run_helm(args, helm_bin=self._helm, timeout_s=self._timeout_s)

    @staticmethod
    def _egress_values(plan: AppDeploymentPlan) -> dict[str, str]:
        """Set together or not at all: a host with no port opens the policy to
        the gateway's whole pod, which is every other tenant's listener."""
        if not plan.egress_host or plan.egress_port <= 0:
            return {}
        return {
            "egress.gateway.host": plan.egress_host,
            "egress.gateway.port": str(plan.egress_port),
            "egress.gateway.namespace": plan.egress_namespace,
        }

    async def remove(self, release: str, *, namespace: str) -> None:
        await run_helm(
            [
                "uninstall",
                release,
                "--namespace",
                namespace,
                # The sweep retries, and the second attempt after a successful
                # uninstall must not be an error: "it is not there" is the
                # outcome this method exists to produce.
                "--ignore-not-found",
                "--wait",
                f"--timeout={int(self._timeout_s)}s",
            ],
            helm_bin=self._helm,
            timeout_s=self._timeout_s,
        )

    async def installed(self, *, namespace: str) -> set[str]:
        """Which App releases this namespace currently holds.

        Read from helm rather than from a table we keep: the cluster is the
        record of what is installed, and a second one would let a crash between
        writing the row and running the install leave an orphan nothing sweeps.
        """
        import json

        out = await run_helm(
            ["list", "--namespace", namespace, "--filter", "^app-", "--output", "json"],
            helm_bin=self._helm,
            timeout_s=self._timeout_s,
            capture=True,
        )
        try:
            listing = json.loads(out or "[]")
        except ValueError:
            logger.warning("helm list returned output that was not JSON for %s", namespace)
            return set()
        return {str(entry.get("name")) for entry in listing if entry.get("name")}


class PgAppDeploymentReconciler:
    """The sweep: make the cluster hold a pod for every pinned, ready version.

    Reads the same pins the image GC reads, so the image and the pod for a
    version appear and disappear together. Failures are counted rather than
    raised — one App whose chart will not install is not a reason to abandon
    every other workspace's, and the next tick tries again from the same
    desired state.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        settings: Settings,
        deployer: AppDeployer | None,
    ) -> None:
        self._engine = engine
        self._settings = settings
        self._deployer = deployer

    async def reconcile(self) -> AppDeploymentReconcileResult:
        if self._deployer is None:
            # A real deployment: self-host without a cluster, a dev box, the CLI
            # runner. Expressed as a missing component rather than a flag, so an
            # absent deployer cannot be called by mistake.
            return AppDeploymentReconcileResult()
        result = AppDeploymentReconcileResult()
        for namespace, plans in (await self._desired()).items():
            wanted = {plan.release: plan for plan in plans}
            try:
                present = await self._deployer.installed(namespace=namespace)
            except Exception:
                logger.warning("could not list App releases in %s", namespace, exc_info=True)
                result = AppDeploymentReconcileResult(
                    installed=result.installed,
                    removed=result.removed,
                    failed=result.failed + len(wanted),
                )
                continue
            result = await self._converge(namespace, wanted, present, result)
        return result

    async def _converge(
        self,
        namespace: str,
        wanted: dict[str, AppDeploymentPlan],
        present: set[str],
        result: AppDeploymentReconcileResult,
    ) -> AppDeploymentReconcileResult:
        installed, removed, failed = result.installed, result.removed, result.failed
        for release, plan in wanted.items():
            try:
                # Unconditional, not "if release not in present": `helm upgrade
                # --install` is how a version's limits or its workspace's egress
                # port reach a pod that already exists, and it is a no-op when
                # nothing changed.
                await self._deployer.ensure(plan)  # type: ignore[union-attr]
                installed += 1
            except Exception:
                logger.warning("could not install App release %s", release, exc_info=True)
                failed += 1
        for release in sorted(present - set(wanted)):
            try:
                await self._deployer.remove(release, namespace=namespace)  # type: ignore[union-attr]
                removed += 1
            except Exception:
                logger.warning("could not remove App release %s", release, exc_info=True)
                failed += 1
        return AppDeploymentReconcileResult(installed=installed, removed=removed, failed=failed)

    async def _desired(self) -> dict[str, list[AppDeploymentPlan]]:
        """Every pinned, ready version that has somewhere to run, by namespace.

        Three conditions, and each is a different sentence to whoever asks why
        their App has no pod: the workspace has a runtime that admits code (so
        there is a namespace and an egress port), the version's build succeeded
        (so there is an image), and a flow still pins it (so something can call
        it). The last is read through `pinned_app_versions`, the same query
        the image GC uses — one answer, so a version cannot have a pod and
        no image.
        """
        namespace = self._settings.app_runtime_namespace
        desired: dict[str, list[AppDeploymentPlan]] = {namespace: []}
        # The *external* name, falling back to the only one. A pod's image is
        # resolved by the kubelet, which is not a pod: cluster DNS is not its
        # resolver, so the in-cluster Service name BuildKit pushes to is a name
        # the node cannot look up. Same vantage as the scanners and the image
        # GC, and the same fall back they take.
        registry = (
            (self._settings.app_build_external_registry or self._settings.app_build_registry or "")
            .strip()
            .rstrip("/")
        )
        if not registry:
            # No registry configured means no images were built, so there is
            # nothing to run. The build reconciler refuses on the same
            # condition, which is why this is a quiet empty rather than a fault.
            return desired
        plans = desired[namespace]
        async with self._engine.begin() as conn:
            for workspace_id in await self._workspaces(conn):
                # `workspace_runtimes`, `app_versions` and the flow tables are
                # all RLS'd, so the sweep is a loop over workspaces with the
                # policy variable set rather than one fleet-wide query. The same
                # shape every cross-workspace sweep here takes.
                await set_tenant(conn, workspace_id)
                runtime = await self._hostable_runtime(conn, workspace_id)
                if runtime is None:
                    continue
                published_pins, draft_pins = await pinned_app_versions_by_source(conn)
                pinned = published_pins | draft_pins
                if not pinned:
                    continue
                rows = (
                    await conn.execute(
                        text(
                            "SELECT v.app_id, v.version, v.image_digest, v.status, v.manifest,"
                            "       v.workspace_id, a.slug"
                            "  FROM app_versions v JOIN apps a ON a.id = v.app_id"
                        )
                    )
                ).all()
                candidates: list[Any] = []
                for row in rows:
                    if not in_scope(row.workspace_id, workspace_id):
                        # Another tenant's version, which only reaches this loop
                        # when RLS is not in force. Installing it here would give
                        # it this workspace's limits, this workspace's egress
                        # port and a NetworkPolicy naming this workspace — see
                        # `in_scope`. Its own iteration installs it.
                        continue
                    if str(row.status) != STATUS_READY or not row.image_digest:
                        continue
                    if (str(row.app_id), int(row.version)) not in pinned:
                        continue
                    candidates.append(row)
                # One draft naming N ready versions was N pods, each with
                # its own requests, in a namespace every tenant shares — so a
                # namespace quota cannot be per-tenant, and this cap is. Past it,
                # what a published flow calls wins over what a draft names, and
                # newer versions over older ones.
                candidates.sort(
                    key=lambda row: (
                        (str(row.app_id), int(row.version)) not in published_pins,
                        -int(row.version),
                    )
                )
                cap = self._settings.app_deploy_max_versions
                if len(candidates) > cap:
                    logger.warning(
                        "workspace %s pins %d deployable App versions; deploying %d"
                        " (TAMTREE_APP_DEPLOY_MAX_VERSIONS)",
                        workspace_id,
                        len(candidates),
                        cap,
                    )
                plans.extend(
                    self._plan(runtime, row, namespace=namespace, registry=registry)
                    for row in candidates[:cap]
                )
        return desired

    def _plan(
        self, runtime: _HostableRuntime, row: Any, *, namespace: str, registry: str
    ) -> AppDeploymentPlan:
        """One version's pod, with its manifest's hints clamped to what the
        workspace is allowed.

        Clamped rather than refused, and clamped *here* rather than at publish,
        because a workspace's plan can change after a version is published — and
        a published version must not become unrunnable because someone
        downgraded a tier.
        """
        manifest = row.manifest if isinstance(row.manifest, dict) else {}
        return AppDeploymentPlan(
            workspace_id=runtime.workspace_id,
            namespace=namespace,
            app_id=str(row.app_id),
            version=int(row.version),
            app_slug=str(row.slug or ""),
            image=(
                f"{registry}/{image_repository(runtime.workspace_id, str(row.app_id))}"
                f"@{row.image_digest}"
            ),
            cpu_millis=_clamp(manifest.get("cpu_millis"), runtime.cpu_millis),
            memory_mb=_clamp(manifest.get("memory_mb"), runtime.memory_mb),
            idle_gc_seconds=runtime.idle_gc_seconds,
            # The same gateway the workspace's own runtime pod gets. An App with
            # no route out where a Code step has one would be a difference
            # between the two node types that nothing in the product promises.
            egress_host=self._egress_host(),
            egress_port=runtime.egress_port if self._egress_host() else 0,
            egress_namespace=self._settings.app_runtime_control_plane_namespace,
        )

    def _egress_host(self) -> str:
        """The gateway's Service name, or empty where this deployment has none.

        Tied to the gateway *chart* being configured, for the reason the runtime
        reconciler ties it to the gateway reconciler: pointing a pod at a gateway
        nobody writes policy into gives it one permitted destination that refuses
        everything, which is worse than the honest no-egress default because it
        looks configured.
        """
        if not (self._settings.app_runtime_egress_chart or "").strip():
            return ""
        return gateway_host(namespace=self._settings.app_runtime_control_plane_namespace)

    async def _workspaces(self, conn: AsyncConnection) -> list[str]:
        """Every workspace id. `workspaces` is the tenant root and carries no
        RLS — the policy column *is* its id."""
        rows = (await conn.execute(text("SELECT id FROM workspaces"))).all()
        return [str(row.id) for row in rows]

    async def _hostable_runtime(
        self, conn: AsyncConnection, workspace_id: str
    ) -> _HostableRuntime | None:
        """This workspace's runtime, if it can host an App pod at all.

        The same status set that can take work at all, and deliberately: a
        sleeping runtime still owns its Apps — waking it must not have to
        install them first — while a workspace still provisioning has nowhere to
        put one yet.

        Not `admits_code`. The isolation floor gates the `code_node`
        entitlement, and a deployment that installed its runtimes with no
        `runtimeClass` still hosts Apps: the App pod comes from the same
        setting, so it has the same posture as the runtime pod beside it, and
        the operator has declared the cluster single-tenant by setting it.
        """
        row = (
            await conn.execute(
                text(
                    "SELECT status, cpu_millis, memory_mb, idle_gc_seconds, egress_port"
                    "  FROM workspace_runtimes WHERE workspace_id = :ws"
                ),
                {"ws": workspace_id},
            )
        ).first()
        if row is None or not admits_work(str(row.status)):
            return None
        return _HostableRuntime(
            workspace_id=workspace_id,
            cpu_millis=int(row.cpu_millis),
            memory_mb=int(row.memory_mb),
            idle_gc_seconds=int(row.idle_gc_seconds),
            egress_port=int(row.egress_port or 0),
        )


@dataclass(frozen=True)
class _HostableRuntime:
    """The columns of `workspace_runtimes` an App pod inherits."""

    workspace_id: str
    cpu_millis: int
    memory_mb: int
    idle_gc_seconds: int
    egress_port: int


def _clamp(hint: object, ceiling: int) -> int:
    """A manifest's resource hint, bounded by the workspace's own ceiling."""
    if not isinstance(hint, (int, str)) or isinstance(hint, bool):
        return ceiling
    try:
        wanted = int(hint)
    except ValueError:
        return ceiling
    return max(1, min(wanted, ceiling))


def build_app_deployment_reconciler(
    engine: AsyncEngine, *, settings: Settings
) -> PgAppDeploymentReconciler:
    """Worker boot's one call. The deployer is present only where a chart is
    configured — its absence is a real deployment (self-host, a dev box, the CLI
    runner), and expressing it as a missing component rather than a flag means
    an absent deployer cannot be called by mistake."""
    chart = (settings.app_runtime_app_chart or "").strip()
    deployer: AppDeployer | None = None
    if chart:
        deployer = HelmAppDeployer(
            chart,
            helm_bin=settings.app_runtime_helm_bin,
            runtime_class=settings.app_runtime_runtime_class,
        )
    return PgAppDeploymentReconciler(engine, settings=settings, deployer=deployer)

"""The control plane's half of the App Runtime (batch 3).

`GrpcWorkspaceRuntime` (batch 1) knows how to dial a runtime and `run_code`
(batch 2) knows how to execute in one. Neither knows *which* runtime, or
whether this workspace is allowed one — those are control-plane questions, and
this module is where they are answered, once, for every surface that asks:

* **the dispatch path** — `PostgresEndpointResolver` turns a workspace id into
  the endpoint the driver dials, or `None`, which the driver treats as a refusal
  and never as a reason to run the code somewhere weaker;
* **the admin surface** — `evaluate_lift()` answers whether a workspace's App
  Runtime can take work: entitlement (a), a healthy runtime speaking a contract
  major we know (b), and the isolation floor (c). It concerns App steps only:
  Code steps and `code_run` are built-in code execution, run in the app's own
  sandbox, and never wait on this answer.

**Reading the older notes below.** Where they say a workspace "loses
`code_node`", read "the admin screen shows its App Runtime as not lifted".
They predate the built-in executor, when the Code node ran on the App Runtime and this
lift gated it. The rules are unchanged; only what depends on them is.

**Nothing is cached.** The security design says the lift is re-evaluated at admission and
never held per deployment, and the reason is the failure it prevents: a
workspace whose runtime went unhealthy an hour ago must lose `code_node` on its
next publish, not on the next redeploy. Each evaluation is one primary-key
lookup on a workspace-scoped connection.

**Self-report is not proof.** The isolation floor here is read from what the pod
said about itself in its last health response. The proof is the escape suite
(batch 5) and the pod spec the reconciler applies (batch 3's Helm work) — this
check exists to refuse the case where the pod *knows* it is running without the
floor, which is a real state (a cluster with no gVisor `runtimeClass` installed
silently schedules on the default one) and a cheap one to catch.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_kernel.hooks import EntitlementGate
from tamtree_kernel.workspace_runtime import CONTRACT_MAJOR, RuntimeEndpoint

from tamtree_server.db.tenant import set_tenant

__all__ = [
    "APP_RUNTIME_FEATURE",
    "STATUS_DEPROVISIONING",
    "STATUS_FAILED",
    "STATUS_PROVISIONING",
    "STATUS_READY",
    "STATUS_REQUESTED",
    "STATUS_SLEEPING",
    "STATUS_UNHEALTHY",
    "STATUS_WAKING",
    "LiftDecision",
    "PostgresEndpointResolver",
    "RuntimeWake",
    "WorkspaceRuntime",
    "any_workspace_runtime",
    "build_channel_credentials",
    "evaluate_lift",
    "isolation_shortfall",
    "load_runtime",
    "posture_mismatch",
]

#: Bring a workspace's scaled-to-zero runtime back and wait for it to serve;
#: `False` when it did not come back in time. A callable rather than a Protocol
#: because it is one verb, and because the thing that implements it lives with
#: the reconciler — which imports this module, so the arrow only points one way.
RuntimeWake = Callable[[str, str], Awaitable[bool]]

#: The entitlement key checks. Named for the capability, not the
#: tier: if product names the plan something else, the plan's mapping changes
#: and this key does not.
APP_RUNTIME_FEATURE = "app_runtime"

STATUS_REQUESTED = "requested"
STATUS_PROVISIONING = "provisioning"
STATUS_READY = "ready"
STATUS_SLEEPING = "sleeping"
STATUS_WAKING = "waking"
STATUS_UNHEALTHY = "unhealthy"
STATUS_DEPROVISIONING = "deprovisioning"
STATUS_FAILED = "failed"

#: The `runtimeClass` values that count as a kernel boundary. `runsc` is
#: gVisor's own binary name and the value most charts use; `gvisor` is the
#: RuntimeClass name Kubernetes distributions ship. Anything else — including
#: an empty string, which is what a pod on the default class reports — is not a
#: boundary between hostile tenants, whatever else it may be.
KERNEL_ISOLATED_CLASSES = frozenset({"gvisor", "runsc"})

#: Release channels (batch 4, migration 1787778260). Desired state: which agent
#: build this workspace gets. `canary` takes the new digest as soon as a release
#: names one; `stable` waits until it has soaked there. Anything unrecognised is
#: read as `stable`, which is the conservative half of the pair.
CHANNEL_STABLE = "stable"
CHANNEL_CANARY = "canary"

_RUNTIME_COLUMNS = (
    "workspace_id, status, status_reason, endpoint, contract_version, agent_version,"
    " image_digest, isolation, cpu_millis, memory_mb, max_timeout_s, idle_gc_seconds,"
    " release_channel, egress_port, mtls_resource_version, last_health_at, last_used_at,"
    " status_since, created_at, updated_at"
)


@dataclass(frozen=True)
class WorkspaceRuntime:
    """One row of `workspace_runtimes` — what the control plane last knew about
    this workspace's runtime. Observed state, not desired: `status` is what the
    reconciler saw, and every reader treats anything but `ready` as "not now"."""

    workspace_id: str
    status: str
    status_reason: str | None
    endpoint: str | None
    contract_version: int | None
    agent_version: str | None
    image_digest: str | None
    isolation: dict[str, Any]
    cpu_millis: int
    memory_mb: int
    max_timeout_s: int
    idle_gc_seconds: int
    #: Desired, unlike everything above it that the reconciler writes: which
    #: agent build this workspace rolls onto first (`stable` or `canary`).
    release_channel: str
    #: This workspace's listener port on the egress gateway — its identity there
    #: (migration 1787864660). Allocated by a sequence at insert, never chosen
    #: and never reissued; the reconciler reads it to render the gateway's
    #: values and to install this workspace's chart, and writes it never.
    egress_port: int
    #: The `resourceVersion` of the mTLS Secret this pod mounts, as the
    #: reconciler last read it from the cluster (migration 1787951060). `None`
    #: where nothing inspects one — the self-host and dev shape. Observed, like
    #: `isolation` and for the same reason: only the thing that dials the
    #: cluster may write down what the cluster said.
    mtls_resource_version: str | None
    last_health_at: datetime | None
    last_used_at: datetime | None
    #: When the current `status` began. Distinct from `updated_at`, which moves
    #: on every reconcile tick: this is what makes "stuck provisioning" a
    #: question with an answer.
    status_since: datetime
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class LiftDecision:
    """Whether the prohibition is lifted for this workspace, and why not.

    `reason` is written for the person who will read it — a workspace admin in
    the App Runtime panel, an operator in an audit row — so it names the
    condition that failed rather than restating the rule.
    """

    lifted: bool
    reason: str | None = None
    #: The runtime's status when there is a row, for the surfaces that show it.
    status: str | None = None
    entitled: bool = False


def isolation_shortfall(isolation: dict[str, Any] | None) -> str | None:
    """Against the pod's last `IsolationReport`, or why not.

    The report carries what the pod can observe about itself. The two floor
    elements it cannot — the per-workspace scoped Secret and the absence of
    platform credentials — are properties of the spec the reconciler applies,
    guaranteed at provisioning time rather than asserted at admission, because
    a pod claiming it holds no credentials would be believing a compromised
    process about its own compromise.

    **This is a question about entitlement, not about health.** A runtime below
    the floor is not broken — on a cluster whose operator has declared it
    single-tenant it is exactly the runtime they asked for — it is a runtime
    that may not take `code_node` work. `posture_mismatch()` is the health
    question, and keeping the two apart is what lets a below-floor runtime be
    `ready` and still refuse a Code step.
    """
    if not isolation:
        return "its runtime has not reported its isolation posture yet"
    runtime_class = str(isolation.get("runtime_class") or "").strip().lower()
    if runtime_class not in KERNEL_ISOLATED_CLASSES:
        return "its runtime is not running under a kernel-isolating runtimeClass"
    if not isolation.get("network_policy_enforced"):
        return "its runtime reports no default-deny network policy"
    if not isolation.get("seccomp_enforced"):
        return "its runtime reports no seccomp profile"
    if not isolation.get("read_only_root_fs"):
        return "its runtime reports a writable root filesystem"
    return None


def posture_mismatch(
    isolation: dict[str, Any] | None, *, expected_runtime_class: str
) -> str | None:
    """Did the cluster give us the pod we asked for? A *health* question.

    The reconciler asks this rather than `isolation_shortfall()`, and the two
    differ on exactly one input. A deployment that deliberately installs its
    runtimes with no `runtimeClass` — a single-tenant cluster with no gVisor,
    `TAMTREE_APP_RUNTIME_RUNTIME_CLASS=""` — gets pods reporting `""`, and those
    pods are working exactly as specified. They lose the `code_node`
    entitlement, through `isolation_shortfall()`, and nothing else.

    What must still be unhealthy is a pod reporting something *other than what
    this deployment asked for*: a hosted deployment specifying `gvisor` and
    getting a pod on the host kernel has had its kernel boundary removed by the
    cluster, which is the failure this tier exists to notice. The other three
    elements are not overridable at all, so a report missing one of them is a
    mismatch whatever the deployment asked for.
    """
    if not isolation:
        return "its runtime has not reported its isolation posture yet"
    wanted = expected_runtime_class.strip().lower()
    reported = str(isolation.get("runtime_class") or "").strip().lower()
    if reported != wanted:
        asked = f"runtimeClass {wanted!r}" if wanted else "no runtimeClass"
        got = repr(reported) if reported else "none"
        return f"its runtime was installed with {asked} but reports {got}"
    if not isolation.get("network_policy_enforced"):
        return "its runtime reports no default-deny network policy"
    if not isolation.get("seccomp_enforced"):
        return "its runtime reports no seccomp profile"
    if not isolation.get("read_only_root_fs"):
        return "its runtime reports a writable root filesystem"
    return None


async def any_workspace_runtime(engine: AsyncEngine) -> bool:
    """Whether any workspace has a runtime row, in any status.

    The api's boot asks this to decide whether the reconcile Schedule is needed
    where settings alone do not say so. FORCE RLS leaves no cross-tenant read,
    so it walks `workspaces` (no RLS) and looks per workspace in one
    transaction, the way the reconciler's own `scan` does. It stops at the first
    row. A `deprovisioning` row counts: the reconciler is what finishes it.
    """
    async with engine.begin() as conn:
        workspaces = (await conn.execute(text("SELECT id FROM workspaces"))).scalars().all()
        for workspace_id in workspaces:
            await set_tenant(conn, str(workspace_id))
            found = (
                await conn.execute(
                    text("SELECT 1 FROM workspace_runtimes WHERE workspace_id = :ws"),
                    {"ws": str(workspace_id)},
                )
            ).first()
            if found is not None:
                return True
    return False


async def load_runtime(conn: AsyncConnection, workspace_id: str) -> WorkspaceRuntime | None:
    """This workspace's runtime row, or `None` when it has none.

    The connection is already workspace-scoped by the caller (`app.workspace_id`
    is set), so RLS — not a WHERE clause someone could forget — is what keeps
    another tenant's endpoint invisible. The `workspace_id` predicate is still
    written, because a row read without one is a row that depends on a session
    variable being set correctly to be correct at all.
    """
    row = (
        await conn.execute(
            text(f"SELECT {_RUNTIME_COLUMNS} FROM workspace_runtimes WHERE workspace_id = :ws"),
            {"ws": workspace_id},
        )
    ).first()
    if row is None:
        return None
    return WorkspaceRuntime(
        workspace_id=str(row.workspace_id),
        status=str(row.status),
        status_reason=row.status_reason,
        endpoint=row.endpoint,
        contract_version=row.contract_version,
        agent_version=row.agent_version,
        image_digest=row.image_digest,
        isolation=dict(row.isolation or {}),
        cpu_millis=int(row.cpu_millis),
        memory_mb=int(row.memory_mb),
        max_timeout_s=int(row.max_timeout_s),
        idle_gc_seconds=int(row.idle_gc_seconds),
        release_channel=str(row.release_channel or CHANNEL_STABLE),
        egress_port=int(row.egress_port),
        mtls_resource_version=row.mtls_resource_version,
        last_health_at=row.last_health_at,
        last_used_at=row.last_used_at,
        status_since=row.status_since,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


#: States a dispatch can bring back by itself. A scaled-to-zero runtime is not a
#: broken one — it is the steady state of an idle workspace — and the
#: row keeps the endpoint, contract major and isolation report it had when it
#: last served, so everything except "is a process listening" is still knowable
#: about it. See `runtime_refusal(wakeable=...)`.
WAKEABLE_STATUSES = frozenset({STATUS_SLEEPING, STATUS_WAKING})


def runtime_refusal(
    runtime: WorkspaceRuntime | None,
    *,
    contract_major: int,
    wakeable: bool = False,
    kernel_isolation_required: bool = True,
) -> str | None:
    """And (c) against one row, or why the runtime cannot take work.

    Split out from `evaluate_lift` because the dispatch path asks exactly this
    question and has no entitlement to check: by the time a step is dispatching,
    admission has already answered (a).

    `wakeable` is the difference between two questions that look like one.
    *May this workspace run code* (admission, and the resolver before it wakes a
    pod) is true of a sleeping runtime: it exists, it met the floor when it last
    served, and a dispatch brings it back. *Is there something listening right
    now* is not. Conflating them would mean an idle workspace losing `code_node`
    on its publish screen for the crime of not having run anything for five
    minutes — the entitlement flickering with traffic, which is not what
    is about.

    `kernel_isolation_required=False` asks the same question *without* the security design's
    floor, for a dispatch the floor does not gate. **What the floor gates is the
    Code node, not tenant code in general**. An App is tenant code too,
    and not an admin's: publishing a version is `_EDITOR` on `/api` and
    `publish:app` on `/v1`, so the editor the floor stops from running a Code
    step can publish the same code as an App entrypoint and call it from an App
    node. What differs is the artifact — published, scanned, digest-pinned, run
    in a pod installed from the same isolation setting as the workspace runtime
    beside it, so the two never differ in posture. On a deployment below the
    floor (`TAMTREE_APP_RUNTIME_RUNTIME_CLASS=""`), then, "no `code_node`" does
    **not** mean "no editor-authored code": the floor is the operator's
    statement about the Code node, and an operator who needs Apps confined too
    restores the runtime class, which puts both back above the floor.
    Everything else — the row, the
    status, the address, the contract major — is asked identically, because
    those are about whether anything can run at all.
    """
    if runtime is None:
        return "no App Runtime is provisioned for this workspace"
    if runtime.status != STATUS_READY and not (wakeable and runtime.status in WAKEABLE_STATUSES):
        return runtime.status_reason or f"its App Runtime is {runtime.status}, not ready"
    if not runtime.endpoint:
        # A sleeping runtime keeps its address — the Service outlives the pod —
        # so this stays the same check for both questions.
        return "its App Runtime is ready but has no address"
    if runtime.contract_version != contract_major:
        # Refused rather than probed, for the reason the client refuses it on
        # the wire: negotiating around a version mismatch is how tenant code
        # ends up dispatched to something we do not understand.
        return (
            f"its App Runtime speaks contract v{runtime.contract_version}"
            f" and this build speaks v{contract_major}"
        )
    if not kernel_isolation_required:
        return None
    return isolation_shortfall(runtime.isolation)


async def evaluate_lift(
    engine: AsyncEngine,
    gate: EntitlementGate,
    workspace_id: str,
    *,
    contract_major: int = CONTRACT_MAJOR,
) -> LiftDecision:
    """The lift condition, all three parts, for one workspace.

    Order matters for what a caller is told: the entitlement is checked first
    because "your plan does not include this" is a different conversation from
    "your runtime is unhealthy", and a workspace without the entitlement should
    not learn the state of a runtime it is not allowed to have.
    """
    entitled = await gate.check(workspace_id, APP_RUNTIME_FEATURE)
    if not entitled:
        return LiftDecision(
            lifted=False, reason="this workspace's plan does not include the App Runtime"
        )
    async with engine.begin() as conn:
        await set_tenant(conn, workspace_id)
        runtime = await load_runtime(conn, workspace_id)
    # `wakeable=True`: admission asks whether this workspace *may* run code, and
    # a scaled-to-zero runtime may. Whether anything is listening this instant is
    # the dispatch path's question, and it has a way to change the answer.
    refusal = runtime_refusal(runtime, contract_major=contract_major, wakeable=True)
    return LiftDecision(
        lifted=refusal is None,
        reason=refusal,
        status=runtime.status if runtime is not None else None,
        entitled=True,
    )


#: How stale `last_used_at` must be before a dispatch rewrites it. The column
#: exists so the reconciler can tell an idle runtime from a busy one, and it is
#: compared against `idle_gc_seconds` (minutes) — so a minute's resolution is all
#: it needs, and stamping every step would put a write on the hot path of every
#: Code node in the product for no extra truth.
USE_STAMP_INTERVAL_S = 60


class PostgresEndpointResolver:
    """Workspace → runtime endpoint, from `workspace_runtimes` (the hosted
    shape). The `StaticEndpointResolver` it replaces answers the same question
    with one address for the whole deployment, which is only ever correct where
    the whole deployment is one tenant.

    Returns `None` for every workspace whose runtime cannot take work — no row,
    not ready, wrong contract major, and, for a Code step, below the isolation
    floor. The driver turns that into a failed step with an operator-legible
    message, which is the behaviour the security design requires and the reason this resolver
    deliberately has no fallback to hand back. The floor is asked of Code and
    not of Apps — `runtime_refusal` carries the argument for that, and it is
    this resolver's only reason for taking a `kind`.

    **It writes demand, never observation.** Two columns, and they are the same
    fact twice: `last_used_at` (throttled) is what lets the reconciler tell an
    idle runtime from a busy one, and `waking` is what a dispatch to a
    scaled-to-zero runtime says out loud so that a second dispatch arriving
    behind it can see one is already in progress. Everything the *pod* claims —
    `status = ready`, the contract major, the isolation report — stays the
    reconciler's to write, because those are observations and this class does
    not observe: it dials nothing, it only asks the waker to bring something
    back and waits for the answer.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        credentials: Any | None = None,
        contract_major: int = CONTRACT_MAJOR,
        waker: RuntimeWake | None = None,
    ) -> None:
        self._engine = engine
        # In-cluster mTLS material (edge ⑦), built once at boot by the caller.
        # `None` is the Compose/self-host case and the test case; the channel is
        # then insecure, which is why the hosted profile is the only place this
        # resolver is wired without one being required of it later.
        self._credentials = credentials
        self._contract_major = contract_major
        # Scale-to-zero. `None` where nothing can be woken — self-host, a
        # test, a deployment that provisions no pods — in which case a sleeping
        # runtime resolves to `None` and the step fails, which is the truthful
        # answer for a deployment with no way to bring one back.
        self._waker = waker

    async def resolve(self, workspace_id: str, *, kind: str = "code") -> RuntimeEndpoint | None:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            runtime = await load_runtime(conn, workspace_id)
            if runtime is not None:
                await self._stamp_use(conn, runtime)
        if runtime is None or not runtime.endpoint:
            return None
        wakeable = self._waker is not None
        if (
            runtime_refusal(
                runtime,
                contract_major=self._contract_major,
                wakeable=wakeable,
                # The floor gates the `code_node` entitlement, so it gates the
                # dispatch of one. An App arriving here was admitted by a
                # control plane that installed its pod from the same isolation
                # setting; see `runtime_refusal`.
                kernel_isolation_required=kind != "app",
            )
            is not None
        ):
            return None
        if runtime.status in WAKEABLE_STATUSES and not await self._wake(runtime):
            return None
        return RuntimeEndpoint(target=runtime.endpoint, credentials=self._credentials)

    async def _stamp_use(self, conn: AsyncConnection, runtime: WorkspaceRuntime) -> None:
        """Record that this workspace's runtime was wanted, at minute
        resolution. Written in the transaction that just read the row, so a
        dispatch costs one round trip rather than two."""
        last = runtime.last_used_at
        if last is not None and (datetime.now(UTC) - last).total_seconds() < USE_STAMP_INTERVAL_S:
            return
        await conn.execute(
            text("UPDATE workspace_runtimes SET last_used_at = now() WHERE workspace_id = :ws"),
            {"ws": runtime.workspace_id},
        )

    async def _wake(self, runtime: WorkspaceRuntime) -> bool:
        """Bring a scaled-to-zero runtime back, and wait for it to serve.

        Synchronous on the dispatch path on purpose. The alternative — refuse the
        step and tell the user to try again once their runtime is up — turns a
        cost optimisation nobody asked for into a visible failure, and the whole
        premise of scale-to-zero is that scaling to zero is invisible except in the bill.
        The wait is bounded by the waker; past that the step fails with a reason
        rather than hanging until its own timeout.

        The row is marked `waking` **before** the wake, so a second dispatch
        arriving behind this one sees a wake in progress rather than starting a
        second one.
        """
        assert self._waker is not None  # guarded by the `wakeable` check above
        if runtime.status != STATUS_WAKING:
            async with self._engine.begin() as conn:
                await set_tenant(conn, runtime.workspace_id)
                await conn.execute(
                    text(
                        "UPDATE workspace_runtimes SET status = :status, status_since = now(),"
                        " status_reason = NULL, updated_at = now()"
                        " WHERE workspace_id = :ws AND status = :from_status"
                    ),
                    {
                        "ws": runtime.workspace_id,
                        "status": STATUS_WAKING,
                        "from_status": STATUS_SLEEPING,
                    },
                )
        return await self._waker(runtime.workspace_id, runtime.endpoint or "")


def build_channel_credentials(settings: Any) -> Any | None:
    """Edge ⑦'s client half: the mTLS material every dial to a runtime carries.

    Three files, all three or none — the platform CA that signs the runtime
    pods' server certificates, and this worker's own certificate and key, which
    the pod's Envoy sidecar requires (`require_client_certificate`). Built once
    at boot and shared by the two things that dial a pod: the dispatch path's
    `PostgresEndpointResolver` and the reconciler's health probe. One object
    means the reconciler cannot end up trusting a runtime the dispatch path
    would refuse to speak to.

    **Hosted refuses to boot without it.** Elsewhere `None` is a legitimate
    answer — a Compose profile on a private network, a `kind` cluster, a test —
    and the channel is then insecure, which is exactly what it looks like. What
    must not happen is a hosted deployment quietly dialing tenant runtimes in
    plaintext because a path was mistyped, so a partial configuration is an
    error rather than a downgrade.
    """
    ca = (getattr(settings, "app_runtime_ca_file", "") or "").strip()
    cert = (getattr(settings, "app_runtime_cert_file", "") or "").strip()
    key = (getattr(settings, "app_runtime_key_file", "") or "").strip()
    supplied = [bool(ca), bool(cert), bool(key)]
    if not any(supplied):
        if settings.is_hosted_profile():
            raise RuntimeError(
                "hosted multi-tenant requires mTLS to the App Runtime: set "
                "TAMTREE_APP_RUNTIME_CA_FILE, TAMTREE_APP_RUNTIME_CERT_FILE and "
                "TAMTREE_APP_RUNTIME_KEY_FILE"
            )
        return None
    if not all(supplied):
        raise RuntimeError(
            "App Runtime mTLS needs all three of TAMTREE_APP_RUNTIME_CA_FILE, "
            "TAMTREE_APP_RUNTIME_CERT_FILE and TAMTREE_APP_RUNTIME_KEY_FILE — "
            "a partial configuration would dial tenant runtimes unauthenticated"
        )
    import grpc

    return grpc.ssl_channel_credentials(
        root_certificates=Path(ca).read_bytes(),
        private_key=Path(key).read_bytes(),
        certificate_chain=Path(cert).read_bytes(),
    )

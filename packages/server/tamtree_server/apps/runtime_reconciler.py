"""The App Runtime's actuator (batch 3) — what makes
`workspace_runtimes` describe a cluster rather than an intention.

Everything else in the App Runtime reads that table. The admin surface writes
desired state into it, the resolver reads an endpoint out of it, admission reads
the isolation floor off it. Until this module existed, a row reached `ready` only
because someone typed it — which is to say the ledger was a document, and every
guarantee built on it was a guarantee about a document.

Three seams, deliberately separate:

* **`RuntimeProvisioner`** — makes the cluster match the row. The Helm
  implementation shells `helm upgrade --install` per workspace, which is the
  whole of "install the runtime chart": Helm is already an idempotent
  declarative apply, and re-implementing that inside an activity would be
  re-implementing the thing whose idempotence the retry policy depends on.
* **`RuntimeProbe`** — dials the pod and asks what it is. This is the only
  component in the control plane that opens a channel to a tenant's runtime for
  a reason other than running their code, and it is why the *isolation report is
  stored rather than probed at admission* (see the 1787519060 migration).
* **`PgWorkspaceRuntimeReconciler`** — the state machine over the two, and the
  only writer of observed state.

**Fail towards refusal, never towards execution.** Every ambiguous outcome here
moves a runtime *away* from `ready`: a probe that times out, a contract major we
do not speak, an isolation report missing an element. The cost of being wrong in
that direction is a workspace that cannot run code and can see exactly why; the
cost of being wrong in the other is tenant code running somewhere that was never
verified to contain it.

**What this module deliberately does not do.** It mints no certificates (the
chart asks cert-manager, or the platform's PKI does it — see the chart's
`certificate.yaml`), it wakes nothing (`sleeping` is scale-to-zero, the next
task in this batch), and it never fabricates an endpoint for a runtime it did
not provision: a deployment with no chart configured still probes and records,
because that is the self-host and dev shape where something else owns the pod.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.models import EgressGatewayResult, RuntimeReconcileResult
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.workspace_runtime import CONTRACT_MAJOR

from tamtree_server.apps.runtime import (
    CHANNEL_CANARY,
    STATUS_DEPROVISIONING,
    STATUS_FAILED,
    STATUS_PROVISIONING,
    STATUS_READY,
    STATUS_REQUESTED,
    STATUS_SLEEPING,
    STATUS_UNHEALTHY,
    STATUS_WAKING,
    WorkspaceRuntime,
    isolation_shortfall,
    load_runtime,
    posture_mismatch,
)
from tamtree_server.apps.runtime_egress import (
    PgEgressGatewayReconciler,
    build_egress_gateway_reconciler,
    gateway_host,
)
from tamtree_server.audit.writer import record_audit
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.settings import Settings

__all__ = [
    "MTLS_SECRET_KEYS",
    "GrpcRuntimeProbe",
    "HelmRuntimeProvisioner",
    "KubectlSecretInspector",
    "PgWorkspaceRuntimeReconciler",
    "RuntimeObservation",
    "RuntimePlan",
    "RuntimeProbe",
    "RuntimeProvisioner",
    "RuntimeWaker",
    "SecretInspector",
    "SecretObservation",
    "admits_code",
    "admits_work",
    "build_workspace_runtime_reconciler",
    "build_workspace_runtime_waker",
    "run_helm",
    "runtime_endpoint",
    "runtime_release_name",
    "secret_shortfall",
]

logger = logging.getLogger("tamtree.app_runtime")

#: The gRPC port the chart's mTLS sidecar listens on. One constant rather than a
#: setting: it is fixed by the chart this control plane installs, and a
#: deployment that changed it would have to change both, which is a coupling
#: better expressed as a shared number than as two settings that can disagree.
RUNTIME_PORT = 50051

#: Statuses the reconciler will not act on. `failed` is terminal by design — an
#: operator has to look — and `sleeping` is a runtime doing exactly what it was
#: told: there is nothing listening, so probing it would report "unreachable"
#: and demote a healthy idle workspace every minute. A sleeping runtime is woken
#: by *demand*, on the dispatch path, not by a sweep.
_INERT = frozenset({STATUS_FAILED, STATUS_SLEEPING})
# Why a reconcile wrote nothing: the row moved under it (see `_write`).
_MOVED = "the runtime changed during this reconcile; the next tick acts on it"


def admits_work(status: str) -> bool:
    """Whether a row in this status can take work at all.

    The same set `runtime_refusal(wakeable=True)` accepts, and deliberately the
    same set: a sleeping runtime *may* run — it exists and a dispatch brings it
    back — so scaling to zero must not read as the runtime going away. Written
    as its own function rather than inlined because several places depend on
    them agreeing, and a boundary that drifts would mean the audit log recording
    flips that never happened while missing the ones that did.

    The App-deployment sweep asks exactly this and nothing more: a
    sleeping runtime still owns its Apps, so waking it must not have to install
    them first, and an App pod's admissibility is not conditioned on the security design's
    floor — see `runtime_refusal`.
    """
    return status in (STATUS_READY, STATUS_SLEEPING, STATUS_WAKING)


def admits_code(status: str, isolation: dict[str, Any] | None) -> bool:
    """Whether this row lets admission lift for `code_node`.

    Status *and* the isolation floor, because since the two were separated a
    runtime can be perfectly healthy and still not admit code: a deployment
    installed with no `runtimeClass` gets pods that work exactly as specified
    and report a posture below the floor. Asking only the status here would make
    the audit log say `code_admitted` for a workspace whose every Code step is
    about to be refused at dispatch.
    """
    return admits_work(status) and isolation_shortfall(isolation) is None


def runtime_release_name(workspace_id: str) -> str:
    """The Helm release, and therefore every object's name. Derived rather than
    stored so a row and its cluster objects cannot drift apart; matches the
    chart's own `workspace-runtime.name` helper, which is what makes the
    endpoint below predictable without asking the cluster."""
    return f"tamtree-rt-{workspace_id}"


def _mtls_secret_name(workspace_id: str) -> str:
    """The Secret the chart mounts, derived the same way the release is. Written
    once here and passed into `RuntimePlan`, so the name the reconciler inspects
    and the name the chart mounts cannot become two different strings."""
    return f"{runtime_release_name(workspace_id)}-tls"


def runtime_endpoint(workspace_id: str, *, namespace: str, port: int = RUNTIME_PORT) -> str:
    """Where the chart's Service answers, as a gRPC target.

    `dns:///` because gRPC re-resolves a `dns:` target on reconnect: a pod that
    is rolled keeps the same Service name and gets a new address, and a client
    holding the resolved IP would keep dialing a pod that no longer exists.
    """
    release = runtime_release_name(workspace_id)
    return f"dns:///{release}.{namespace}.svc.cluster.local:{port}"


@dataclass(frozen=True)
class RuntimePlan:
    """The desired shape of one workspace's runtime — the row's columns, turned
    into the values the chart takes. Everything here is control-plane state; the
    pod is told its own limits and nothing about anyone else's."""

    workspace_id: str
    namespace: str
    image_digest: str
    cpu_millis: int
    memory_mb: int
    idle_gc_seconds: int
    mtls_secret: str
    #: The one address this pod's NetworkPolicy will permit outbound, and the
    #: port that identifies it there (batch 5). Empty host means no gateway is
    #: configured for this deployment, and the chart's default applies: egress
    #: is DNS and nothing else, which is the safe direction to be wrong in.
    egress_host: str = ""
    egress_port: int = 0
    #: Where the gateway runs, for the pod's egress NetworkPolicy — a namespace
    #: selector, not an address, because the CNI matches pods and not DNS names.
    egress_namespace: str = ""
    #: The mTLS Secret's `resourceVersion`, carried into a pod annotation
    #: so a rotated certificate actually reaches the process serving it. A
    #: mounted Secret updates in place, but Envoy read the files at boot and
    #: would serve the old chain until something restarted it.
    mtls_version: str = ""


@dataclass(frozen=True)
class RuntimeObservation:
    """What a pod said about itself, or why it could not be asked.

    `error` and `serving` are separate because they are different facts: a pod
    that answers `NOT_SERVING` is up and honest about not being ready, and a pod
    that cannot be dialed at all may not exist. Both refuse work; only the
    second is a reason to keep provisioning.
    """

    serving: bool = False
    contract_version: int | None = None
    agent_version: str | None = None
    isolation: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@runtime_checkable
class RuntimeProvisioner(Protocol):
    """Makes the cluster match one row. Every method is idempotent, because the
    activity that calls them is retried and the schedule that starts it ticks
    again regardless."""

    async def ensure(self, plan: RuntimePlan) -> None: ...

    async def remove(self, workspace_id: str, *, namespace: str) -> None: ...

    async def scale(self, workspace_id: str, *, namespace: str, awake: bool) -> None:
        """Zero replicas or one. Deliberately not an integer — one pod per
        workspace is a correctness property (the agent's idempotency ledger is
        per process), so the only scaling this system does is on and off."""
        ...


@runtime_checkable
class RuntimeProbe(Protocol):
    """Dials a runtime's `Health` and reports what it said."""

    async def probe(self, endpoint: str) -> RuntimeObservation: ...


#: The only keys a runtime's mTLS Secret may hold, and the only ones its Envoy
#: reads (`envoy-configmap.yaml`): the pod's own chain, its key, and the CA that
#: signs the engine workers' client certificates. Anything else in there is
#: something someone put into the one Secret this pod mounts — overview risk 3
#: arriving — and it is *checked* rather than trusted precisely because the pod
#: cannot check it for itself.
MTLS_SECRET_KEYS = frozenset({"tls.crt", "tls.key", "ca.crt"})

#: The label the chart stamps on every object it owns. On the Secret it answers
#: the question a name cannot: *whose* identity is this. A Secret named for one
#: workspace but issued for another is a pod serving another tenant's
#: certificate, which is the single failure mTLS exists to prevent.
WORKSPACE_LABEL = "tamtree.io/workspace-id"


@dataclass(frozen=True)
class SecretObservation:
    """What the cluster says about the one Secret this pod mounts.

    `found` and `error` are separate for the same reason they are on
    `RuntimeObservation`: a Secret that is not there yet is a runtime waiting on
    its issuer, and a Secret that could not be *read* is a control plane that
    cannot see its own cluster. Both refuse work; only the first is a reason to
    keep waiting rather than to page someone.

    **No values.** `keys` is key names. Nothing here carries secret material,
    and nothing that produces a `SecretObservation` may start to: the whole
    point of this object is to assert that a Secret holds a pod's identity and
    nothing else, and a version of it that read the identity would be a second
    place the identity lives.
    """

    found: bool = False
    resource_version: str | None = None
    keys: frozenset[str] = frozenset()
    workspace_id: str | None = None
    error: str | None = None


@runtime_checkable
class SecretInspector(Protocol):
    """Reads one Secret and reports its shape — never its contents."""

    async def inspect(self, name: str, *, namespace: str) -> SecretObservation: ...


class KubectlSecretInspector:
    """`kubectl get secret`, for the three facts the floor needs.

    Shelling out rather than taking the `kubernetes` client as a dependency, for
    the reason `HelmRuntimeProvisioner` already gives: this control plane drives
    its cluster through the cluster's own CLIs, with the same kubeconfig and the
    same RBAC. An API client would be a second authentication path to keep in
    step with the first, for one `GET`.

    The material does cross the pipe — `-o json` is the only output form that
    can enumerate `data`'s **keys**, and `-o jsonpath` cannot — so it is
    discarded in the one expression that parses it. It is never stored, never
    logged, and never put in an exception: the failure paths below report
    `kubectl`'s stderr and nothing from stdout.
    """

    def __init__(self, *, kubectl_bin: str = "kubectl", timeout_s: float = 15.0) -> None:
        self._kubectl = kubectl_bin
        self._timeout_s = timeout_s

    async def inspect(self, name: str, *, namespace: str) -> SecretObservation:
        process = await asyncio.create_subprocess_exec(
            self._kubectl,
            "get",
            "secret",
            name,
            "--namespace",
            namespace,
            "--output",
            "json",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(process.communicate(), timeout=self._timeout_s)
        except TimeoutError:
            process.kill()
            await process.wait()
            return SecretObservation(error="its mTLS Secret could not be read (timed out)")
        if process.returncode != 0:
            detail = (err or b"").decode(errors="replace").strip()
            if "notfound" in detail.lower().replace(" ", ""):
                return SecretObservation(found=False)
            logger.warning("kubectl get secret %s failed: %s", name, detail[-500:])
            return SecretObservation(error="its mTLS Secret could not be read from the cluster")
        try:
            document = json.loads(out or b"{}")
        except ValueError:
            return SecretObservation(error="its mTLS Secret came back unreadable")
        metadata = document.get("metadata") or {}
        # `.keys()` and nothing else: the values are the pod's private key.
        return SecretObservation(
            found=True,
            resource_version=str(metadata.get("resourceVersion") or "") or None,
            keys=frozenset((document.get("data") or {}).keys()),
            workspace_id=(metadata.get("labels") or {}).get(WORKSPACE_LABEL),
        )


def secret_shortfall(
    observation: SecretObservation, *, workspace_id: str, secret_name: str
) -> str | None:
    """The two unobservable floor elements, checked against the cluster.

    Every message here is read by a workspace admin who cannot see a cluster, so
    each names what is wrong rather than what was expected.

    **The label check is as strong as the platform makes it.** The chart we ship
    stamps `tamtree.io/workspace-id` onto the Secret through the Certificate's
    `secretTemplate`, so on that path a Secret issued for the wrong tenant is
    caught here. A platform running its own PKI may not label its Secrets at
    all, and that is a supported shape — so an absent label is accepted rather
    than treated as a mismatch. Refusing it would turn this check into a
    compatibility break instead of a control, and the deployments it would break
    are the ones that never had the failure it detects.
    """
    if observation.error is not None:
        return observation.error
    if not observation.found:
        return f"its mTLS identity ({secret_name}) has not been issued yet"
    extra = observation.keys - MTLS_SECRET_KEYS
    if extra:
        # Named, because the point is to make the addition visible. The names of
        # the keys, never their values.
        return "its mTLS Secret carries material beyond the runtime's own identity: " + ", ".join(
            sorted(extra)
        )
    missing = MTLS_SECRET_KEYS - observation.keys
    if missing:
        return "its mTLS identity is incomplete: " + ", ".join(sorted(missing)) + " is missing"
    if observation.workspace_id is not None and observation.workspace_id != workspace_id:
        return "its mTLS Secret was issued for a different workspace"
    return None


async def run_helm(
    args: list[str], *, helm_bin: str, timeout_s: float, capture: bool = False
) -> str:
    """Shell one helm invocation, or raise with the line an operator needs.

    Module-level rather than a method because three different things install
    charts here — a workspace's runtime, the shared egress gateway, and a
    pinned App version — and the part they share is not the release, it is what
    a failed `helm` looks like from Python: a `RuntimeError` carrying the last
    line of stderr, with the verbose remainder logged rather than propagated
    into a `status_reason` a workspace admin reads.

    `capture` returns stdout, for the one caller that asks helm a *question*
    (`helm list`) rather than telling it to do something.
    """
    process = await asyncio.create_subprocess_exec(
        helm_bin,
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        # Past helm's own `--timeout`, because a helm that ignores its timeout
        # is exactly the case this guard exists for.
        out, err = await asyncio.wait_for(process.communicate(), timeout=timeout_s + 15)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise RuntimeError(f"helm {args[0]} timed out after {timeout_s:.0f}s") from None
    if process.returncode != 0:
        detail = (err or b"").decode(errors="replace").strip().splitlines()
        tail = detail[-1] if detail else "no output"
        logger.warning("helm %s failed: %s", shlex.join(args[:2]), "\n".join(detail[-10:]))
        raise RuntimeError(f"helm {args[0]} failed: {tail}")
    return (out or b"").decode(errors="replace") if capture else ""


class HelmRuntimeProvisioner:
    """`helm upgrade --install` per workspace, one release each.

    Shelling out rather than driving the Kubernetes API is the deliberate
    choice. The chart is the artifact the runtime repo versions, signs and
    publishes alongside the agent image (Pipeline A stage 7) — installing it any
    other way would mean the control plane maintaining a second, unversioned
    description of the same pod, and the two would disagree exactly once, in
    production, about something like `runtimeClassName`.

    `--atomic` matters more here than in an ordinary deploy: a partial apply
    could leave a pod running without the NetworkPolicy that arrived after it.
    Rolling back on failure means the cluster is either fully at the new shape
    or fully at the old one, and both of those are shapes we have described.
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
        # `TAMTREE_APP_RUNTIME_RUNTIME_CLASS`, and the *same* value the App
        # deployer installs its pods with. Passed explicitly rather than left to
        # the chart's default so that one setting describes the whole
        # deployment's kernel boundary; a chart default that only some pods take
        # is how the two halves come to differ.
        self._runtime_class = runtime_class
        self._extra_values = dict(extra_values or {})

    async def ensure(self, plan: RuntimePlan) -> None:
        values = {
            "workspace.id": plan.workspace_id,
            "image.digest": plan.image_digest,
            "resources.cpuMillis": str(plan.cpu_millis),
            "resources.memoryMb": str(plan.memory_mb),
            "idleGcSeconds": str(plan.idle_gc_seconds),
            "mtls.secretName": plan.mtls_secret,
            "mtls.secretVersion": plan.mtls_version,
            "isolation.runtimeClass": self._runtime_class,
            **self._egress_values(plan),
            **self._extra_values,
        }
        args = [
            "upgrade",
            "--install",
            runtime_release_name(plan.workspace_id),
            self._chart,
            "--namespace",
            plan.namespace,
            "--create-namespace",
            "--atomic",
            "--wait",
            f"--timeout={int(self._timeout_s)}s",
        ]
        for key, value in values.items():
            args += ["--set", f"{key}={value}"]
        await self._run(args)

    @staticmethod
    def _egress_values(plan: RuntimePlan) -> dict[str, str]:
        """The pod's one way out, or nothing at all.

        Set together or not at all: a host with no port would open the
        NetworkPolicy to the gateway's whole pod, which is every other tenant's
        listener — the port is not a detail of the address here, it is the half
        that makes the address a tenant boundary.
        """
        if not plan.egress_host or plan.egress_port <= 0:
            return {}
        return {
            "egress.gateway.host": plan.egress_host,
            "egress.gateway.port": str(plan.egress_port),
            "egress.gateway.namespace": plan.egress_namespace,
        }

    async def scale(self, workspace_id: str, *, namespace: str, awake: bool) -> None:
        """`helm upgrade --reset-then-reuse-values --set sleeping=<bool>`.

        Reusing the release's values is what makes this safe to call from the
        dispatch path: it changes the one value and leaves the workspace's
        limits, digest and Secret name exactly as the last full apply left them.
        Setting them again from here would mean a wake silently re-applying a
        digest the reconciler had not yet decided to roll to.

        **Not plain `--reuse-values`**, which additionally ignores the *chart's*
        defaults: ship a chart version that adds any new value and the next wake
        of every existing workspace fails to render — `nil pointer evaluating
        interface {}.podSelector` — because the release predates the key and no
        default is consulted. Observed on a cluster the day the workspace
        policy gained its App-pod egress rule. `--reset-then-reuse-values` keeps
        the release's own explicit values and takes chart defaults for the rest,
        which is the property this method actually wanted.
        """
        await self._run(
            [
                "upgrade",
                runtime_release_name(workspace_id),
                self._chart,
                "--namespace",
                namespace,
                "--reset-then-reuse-values",
                "--set",
                f"sleeping={'false' if awake else 'true'}",
                "--wait",
                f"--timeout={int(self._timeout_s)}s",
            ]
        )

    async def remove(self, workspace_id: str, *, namespace: str) -> None:
        # `--ignore-not-found`: the reconciler retries, and the second attempt
        # after a successful uninstall must not be an error — "it is not there"
        # is the outcome this method exists to produce.
        await self._run(
            [
                "uninstall",
                runtime_release_name(workspace_id),
                "--namespace",
                namespace,
                "--ignore-not-found",
                "--wait",
                f"--timeout={int(self._timeout_s)}s",
            ]
        )

    async def _run(self, args: list[str]) -> None:
        await run_helm(args, helm_bin=self._helm, timeout_s=self._timeout_s)


class GrpcRuntimeProbe:
    """`Health` over edge ⑦, with the same credentials the dispatch path uses.

    Sharing one `ChannelCredentials` object with `PostgresEndpointResolver` is
    not a micro-optimisation: it means the reconciler cannot certify a runtime
    the dispatch path would refuse to speak to, which is a way for a workspace
    to be `ready` and unusable at the same time.

    grpc and the generated stubs are imported lazily, exactly as the driver
    imports them, so a worker without the optional extra installed still boots
    and simply reports every runtime unreachable — a refusal, and a legible one.
    """

    def __init__(self, *, credentials: Any | None = None, timeout_s: float = 5.0) -> None:
        self._credentials = credentials
        self._timeout_s = timeout_s

    async def probe(self, endpoint: str) -> RuntimeObservation:
        try:
            import grpc
            import tamtree_runtime_proto as rt
        except ImportError:
            return RuntimeObservation(
                error="the App Runtime client is not installed on this worker"
            )
        channel = (
            grpc.aio.secure_channel(endpoint, self._credentials)
            if self._credentials is not None
            else grpc.aio.insecure_channel(endpoint)
        )
        try:
            reply = await channel.unary_unary(
                "/tamtree.runtime.v1.RuntimeService/Health",
                request_serializer=rt.HealthRequest.SerializeToString,
                response_deserializer=rt.HealthResponse.FromString,
            )(rt.HealthRequest(), timeout=self._timeout_s)
        except grpc.aio.AioRpcError as error:
            return RuntimeObservation(error=_explain_probe(grpc, error))
        finally:
            await channel.close()
        report = reply.isolation
        return RuntimeObservation(
            serving=reply.status == rt.ServingStatus.SERVING_STATUS_SERVING,
            contract_version=reply.contract_version,
            agent_version=reply.agent_version or None,
            isolation={
                "runtime_class": report.runtime_class,
                "network_policy_enforced": report.network_policy_enforced,
                "seccomp_enforced": report.seccomp_enforced,
                "read_only_root_fs": report.read_only_root_fs,
            },
        )


def _explain_probe(grpc: Any, error: Any) -> str:
    """Why the pod could not be asked, in the words a workspace admin sees on
    the App Runtime panel. Never the gRPC debug string: it carries the target
    address and the peer's certificate subject."""
    code = error.code()
    if code == grpc.StatusCode.UNAVAILABLE:
        return "its App Runtime is not answering yet"
    if code == grpc.StatusCode.DEADLINE_EXCEEDED:
        return "its App Runtime did not answer a health check in time"
    if code == grpc.StatusCode.UNAUTHENTICATED:
        return "its App Runtime rejected this cluster's client certificate"
    return f"its App Runtime failed a health check ({code.name.lower()})"


class PgWorkspaceRuntimeReconciler:
    """`WorkspaceRuntimeReconciler` seam, on the worker's engine login.

    The engine role holds a **column-scoped** UPDATE over the observed columns
    (migration 1787519060) plus DELETE (1787605460), and nothing else: this
    class structurally cannot rewrite a workspace's limits or its `requested_by`,
    which is the division the table was designed around — the admin surface
    decides, the reconciler observes.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        settings: Settings | None = None,
        provisioner: RuntimeProvisioner | None = None,
        probe: RuntimeProbe | None = None,
        egress: PgEgressGatewayReconciler | None = None,
        secrets: SecretInspector | None = None,
        contract_major: int = CONTRACT_MAJOR,
    ) -> None:
        self._engine = engine
        self._settings = settings or Settings()
        self._provisioner = provisioner
        self._probe = probe or GrpcRuntimeProbe()
        # Batch 5: the fleet-wide half of the actuator. `None` where this
        # deployment has no gateway, in which case tenant pods are installed
        # with no egress at all — see `build_egress_gateway_reconciler`.
        self._egress = egress
        # The floor's two unobservable elements. `None` where nothing can
        # look — a deployment with no `kubectl`, a test, the self-host shape —
        # and there the guarantee stays what it was before this landed: a
        # property of the spec, asserted rather than checked. That is a weaker
        # claim and the code says so by having no inspector rather than by a
        # flag that makes an unchecked Secret look checked.
        self._secrets = secrets
        self._contract_major = contract_major
        #: digest -> (monotonic stamp, verdict). See `_canary_has_soaked`.
        self._soak_cache: dict[str, tuple[float, bool]] = {}

    # --- the fleet's egress -------------------------------------------------

    async def reconcile_egress(self) -> EgressGatewayResult:
        """Render every workspace's egress policy into the shared gateway.

        The one method on this seam that is not about a single workspace, and it
        is here rather than on a seam of its own because it is the same actuator:
        the gateway holds the policy for the pods this class installs, and the
        two would drift the moment they were reconciled on different cadences.
        Called once per tick, *before* the per-workspace fan-out, so a runtime
        coming up this tick finds its listener already there.
        """
        if self._egress is None:
            return EgressGatewayResult(workspaces=0, applied=False)
        return await self._egress.reconcile_egress()

    # --- the sweep ---------------------------------------------------------

    async def scan(self, *, limit: int) -> list[str]:
        """Workspaces needing attention, most stale first.

        `workspace_runtimes` carries FORCE RLS, so there is no cross-tenant read
        to make: the sweep sets `app.workspace_id` per workspace exactly as the
        KB and retention sweeps do. It does so inside **one** transaction rather
        than one per workspace — the per-workspace read is a primary-key lookup,
        and paying a connection checkout for each of them is what would make
        this cadence expensive rather than the lookups themselves.

        Two kinds of row come back: anything not `ready` (there is work to do)
        and `ready` rows whose health report has aged past the interval. The
        second is the security-relevant half — see the migration — so it is not
        an optimisation to be tuned away.
        """
        cutoff = datetime.now(UTC) - timedelta(seconds=self._settings.app_runtime_health_interval_s)
        actionable: list[tuple[datetime, str]] = []
        async with self._engine.begin() as conn:
            for workspace_id in await self._workspaces(conn):
                await set_tenant(conn, workspace_id)
                row = (
                    await conn.execute(
                        text(
                            "SELECT status, last_health_at, updated_at FROM workspace_runtimes"
                            " WHERE workspace_id = :ws"
                        ),
                        {"ws": workspace_id},
                    )
                ).first()
                if row is None or row.status in _INERT:
                    continue
                stale = row.last_health_at is None or row.last_health_at < cutoff
                if row.status != STATUS_READY or stale:
                    actionable.append((row.last_health_at or row.updated_at, workspace_id))
        # Oldest observation first: a runtime nobody has heard from in ten
        # minutes is more urgent than one checked a minute ago, and a capped tick
        # must not starve it by processing whichever ids sort first.
        actionable.sort(key=lambda item: item[0])
        return [workspace_id for _, workspace_id in actionable[:limit]]

    async def _workspaces(self, conn: AsyncConnection) -> list[str]:
        """Every workspace id. `workspaces` is the tenant root and carries no
        RLS — the policy column *is* its id — which is what makes this the one
        cross-workspace read the sweep is allowed."""
        rows = (await conn.execute(text("SELECT id FROM workspaces"))).all()
        return [str(row.id) for row in rows]

    # --- one runtime -------------------------------------------------------

    async def reconcile(self, workspace_id: str) -> RuntimeReconcileResult:
        """Apply, dial, record — in that order, and never inside a transaction.

        Helm applies and gRPC dials take seconds; holding a workspace-scoped
        transaction open across them would idle a connection per runtime for the
        whole tick. The row is read at the start and written at the end, and
        every write is a compare-and-set on the `(status, status_since)` that
        was read: a release or a re-request that landed mid-reconcile wins, the
        write finds no row, and the *next* tick acts on what the row now says.
        A last-writer-wins write here would put `ready` back over a release,
        reopening code admission on a runtime the admin just let go.
        """
        runtime = await self._load(workspace_id)
        if runtime is None:
            return RuntimeReconcileResult(
                workspace_id=workspace_id, status="absent", reason="no runtime row"
            )
        if runtime.status in _INERT:
            return RuntimeReconcileResult(workspace_id=workspace_id, status=runtime.status)

        if runtime.status == STATUS_DEPROVISIONING:
            return await self._release(runtime)
        return await self._converge(runtime)

    async def _release(self, runtime: WorkspaceRuntime) -> RuntimeReconcileResult:
        """Tear the pod down, then drop the row.

        Order is the whole of it. Deleting the row first would leave a pod
        running for a tenant the control plane no longer believes has one —
        untracked compute, executing whatever was already dispatched to it, with
        nothing left that knows to go and stop it.
        """
        if self._provisioner is not None:
            await self._provisioner.remove(
                runtime.workspace_id, namespace=self._settings.app_runtime_namespace
            )
        async with self._scoped(runtime.workspace_id) as conn:
            # Only the release that was read. A re-request that arrived during
            # the uninstall reset the row to `requested` (and its clock); that
            # row is a new runtime the API has already promised, so it stays
            # and the next tick installs it.
            deleted = (
                await conn.execute(
                    text(
                        "DELETE FROM workspace_runtimes WHERE workspace_id = :ws"
                        " AND status = :seen_status AND status_since = :seen_since"
                    ),
                    {
                        "ws": runtime.workspace_id,
                        "seen_status": runtime.status,
                        "seen_since": runtime.status_since,
                    },
                )
            ).rowcount
        if not deleted:
            logger.info(
                "app runtime for workspace %s was requested again during its release;"
                " keeping the new request",
                runtime.workspace_id,
            )
            return RuntimeReconcileResult(
                workspace_id=runtime.workspace_id,
                status=STATUS_DEPROVISIONING,
                changed=False,
                reason=_MOVED,
            )
        logger.info("app runtime released for workspace %s", runtime.workspace_id)
        return RuntimeReconcileResult(
            workspace_id=runtime.workspace_id, status=STATUS_DEPROVISIONING, changed=True
        )

    async def _converge(self, runtime: WorkspaceRuntime) -> RuntimeReconcileResult:
        endpoint = runtime.endpoint or self._endpoint_for(runtime.workspace_id)
        if self._should_sleep(runtime):
            return await self._sleep(runtime, endpoint)
        # Read before the apply, because the apply carries the version into the
        # pod's annotation and a stale one would roll the pod to the certificate
        # it already had. `None` where nothing inspects Secrets at all.
        secret = await self._inspect_secret(runtime)
        if await self._needs_apply(runtime, secret):
            if runtime.status == STATUS_REQUESTED:
                # Written before the apply, not after: an apply that takes
                # thirty seconds and a worker that dies at second twenty must not
                # leave the row saying `requested`, or the next tick starts a
                # second install of a release that is already half in.
                if not await self._write(runtime, status=STATUS_PROVISIONING, endpoint=endpoint):
                    return self._moved(runtime)
                runtime = await self._reload(runtime)
            try:
                await self._apply(runtime, secret)
            except RuntimeError as error:
                return await self._provision_failed(runtime, str(error), endpoint)
        if endpoint is None:
            return await self._record(
                runtime,
                status=STATUS_PROVISIONING,
                reason="this deployment does not provision App Runtimes and none is registered",
                endpoint=None,
            )
        shortfall = self._secret_refusal(runtime, secret)
        if shortfall is not None:
            # The floor's two unobservable elements, and the pod is not dialed:
            # a runtime whose identity is wrong must not be asked whether it is
            # healthy, because a healthy answer would be the more convincing of
            # the two facts and the wrong one to act on.
            if secret is not None and not secret.found:
                # Waiting on an issuer is the ordinary first minute of a
                # runtime's life, so it is bounded by the provisioning patience
                # rather than called a failure immediately.
                return await self._provision_failed(runtime, shortfall, endpoint)
            return await self._record(
                runtime, status=STATUS_UNHEALTHY, reason=shortfall, endpoint=endpoint, secret=secret
            )

        observation = await self._probe.probe(endpoint)
        refusal = self._refusal(observation)
        if refusal is None:
            return await self._record(
                runtime,
                status=STATUS_READY,
                reason=None,
                endpoint=endpoint,
                observed=observation,
                secret=secret,
            )
        if not observation.serving and observation.error is not None:
            # Unreachable. A runtime that was `ready` is now `unhealthy`; one
            # that was still coming up stays `provisioning` until it runs out of
            # patience, because "not answering yet" is the normal first ten
            # seconds of a pod's life.
            if runtime.status in (STATUS_REQUESTED, STATUS_PROVISIONING, STATUS_WAKING):
                return await self._provision_failed(runtime, refusal, endpoint)
            return await self._record(
                runtime,
                status=STATUS_UNHEALTHY,
                reason=refusal,
                endpoint=endpoint,
                secret=secret,
            )
        # It answered, and what it said disqualifies it: a contract major we do
        # not speak, or an isolation floor it no longer meets. That is a
        # *reported* state, not a transient one, so it is recorded as unhealthy
        # immediately rather than waited out — admission is reading this row.
        return await self._record(
            runtime,
            status=STATUS_UNHEALTHY,
            reason=refusal,
            endpoint=endpoint,
            observed=observation,
            secret=secret,
        )

    async def _inspect_secret(self, runtime: WorkspaceRuntime) -> SecretObservation | None:
        """What the cluster says about this workspace's mTLS Secret, or `None`
        where nothing looks. Only asked of deployments that provision: a control
        plane that did not install the pod did not install its Secret either,
        and inspecting one it does not own would report a shortfall it has no
        way to fix."""
        if self._secrets is None or self._provisioner is None:
            return None
        return await self._secrets.inspect(
            _mtls_secret_name(runtime.workspace_id),
            namespace=self._settings.app_runtime_namespace,
        )

    def _secret_refusal(
        self, runtime: WorkspaceRuntime, secret: SecretObservation | None
    ) -> str | None:
        if secret is None:
            return None
        return secret_shortfall(
            secret,
            workspace_id=runtime.workspace_id,
            secret_name=_mtls_secret_name(runtime.workspace_id),
        )

    def _should_sleep(self, runtime: WorkspaceRuntime) -> bool:
        """A `ready` runtime nobody has used for `idle_gc_seconds`.

        Only from `ready`, and only with a provisioner: sleeping is an *action*
        on the cluster, so a deployment that cannot scale a pod must not record
        that it did. `idle_gc_seconds = 0` is the opt-out — a workspace that
        wants its runtime always warm, which is a real request and a settable
        one rather than an argument to have.

        A runtime that has never been used counts its idleness from when it
        became ready. Otherwise a workspace that provisioned one and did not
        immediately run anything would keep a pod forever, which is precisely
        the bill this decision exists to stop.
        """
        if self._provisioner is None or runtime.status != STATUS_READY:
            return False
        if runtime.idle_gc_seconds <= 0:
            return False
        idle_since = runtime.last_used_at or runtime.status_since
        return (datetime.now(UTC) - idle_since).total_seconds() >= runtime.idle_gc_seconds

    async def _sleep(
        self, runtime: WorkspaceRuntime, endpoint: str | None
    ) -> RuntimeReconcileResult:
        """Scale to zero. The row keeps its endpoint, contract major and
        isolation report — the Service outlives the pod, and everything else the
        row knows was true when it last served and will be true again when it
        wakes. Discarding them would make a sleeping runtime indistinguishable
        from one that never worked, and admission reads exactly those fields."""
        provisioner = self._provisioner
        if provisioner is None:  # pragma: no cover - guarded by `_should_sleep`
            return RuntimeReconcileResult(workspace_id=runtime.workspace_id, status=runtime.status)
        await provisioner.scale(
            runtime.workspace_id, namespace=self._settings.app_runtime_namespace, awake=False
        )
        return await self._record(
            runtime,
            status=STATUS_SLEEPING,
            reason="idle, scaled to zero — the next step wakes it",
            endpoint=endpoint,
        )

    def _refusal(self, observation: RuntimeObservation) -> str | None:
        """Why this observation does not make a runtime `ready`.

        The same three questions admission asks of the stored row, asked here of
        the live answer — deliberately, because a reconciler with a laxer
        standard than admission would certify runtimes that then refuse every
        step, and the row would be the only place the disagreement showed.
        """
        if observation.error is not None:
            return observation.error
        if not observation.serving:
            return "its App Runtime is up but reports that it is not serving"
        if observation.contract_version != self._contract_major:
            return (
                f"its App Runtime speaks contract v{observation.contract_version}"
                f" and this build speaks v{self._contract_major}"
            )
        # `posture_mismatch`, not `isolation_shortfall`: the question here is
        # whether the cluster gave us the pod this deployment asked for, and a
        # deployment that asked for no `runtimeClass` got one. A pod that
        # reports something *other* than what was asked has had its boundary
        # changed underneath us and is unhealthy, exactly as before. Which
        # workspaces may then run code is `evaluate_lift`'s question, and it
        # still asks it of the floor.
        return posture_mismatch(
            observation.isolation,
            expected_runtime_class=self._settings.app_runtime_runtime_class,
        )

    async def _needs_apply(
        self, runtime: WorkspaceRuntime, secret: SecretObservation | None = None
    ) -> bool:
        """Whether the cluster is asked to converge this tick.

        A steady-state `ready` runtime is probed and nothing more: re-applying a
        chart for every workspace every health interval would make the sweep's
        cadence a load on the API server rather than on this worker. The two
        cases that do apply are the ones where the cluster might not match — a
        runtime that is not ready, and a rollout (the desired digest is not the
        one the pod reported).
        """
        if self._provisioner is None:
            return False
        if runtime.status != STATUS_READY:
            return True
        # The certificate rotated under a running pod. A mounted Secret
        # updates in place, but Envoy read those files at boot and would keep
        # serving the old chain until something restarted it — so a rotation
        # nobody acts on becomes an expired certificate nobody expected, and
        # edge ⑦ goes down for this tenant at a moment unrelated to any deploy.
        if (
            secret is not None
            and secret.resource_version is not None
            and secret.resource_version != runtime.mtls_resource_version
        ):
            return True
        desired = await self._desired_digest(runtime)
        return bool(desired) and runtime.image_digest != desired

    async def _desired_digest(self, runtime: WorkspaceRuntime) -> str:
        """Which agent build *this* workspace should be running (stage 8).

        Canary-by-workspace, expressed as a resolution rather than as a
        schedule. A release sets both digests at once and this decides who moves
        when:

        - a `canary` workspace takes the canary digest as soon as there is one;
        - everyone else takes the stable digest — **unless** stable has just
          become the digest still soaking on the canary fleet, in which case
          this workspace keeps what it is running until the soak is done.

        The hold is deliberately narrow. It applies only to a `ready` runtime
        that already has a pod: a workspace provisioning its first runtime during
        a promotion window gets the current stable digest immediately, because
        there is no running pod to protect and refusing to install one would be
        the worse outcome. And it applies only while stable *equals* the canary
        digest, so setting stable to anything else — which is what a rollback is
        — rolls everywhere at once. A rollback that has to soak for a day is not
        a rollback.
        """
        stable = (self._settings.app_runtime_image_digest or "").strip()
        canary = (self._settings.app_runtime_canary_digest or "").strip()
        if runtime.release_channel == CHANNEL_CANARY and canary:
            return canary
        current = runtime.image_digest
        promoting = bool(stable) and stable == canary
        holdable = (
            promoting and runtime.status == STATUS_READY and bool(current) and current != stable
        )
        if holdable and current is not None and not await self._canary_has_soaked(stable):
            return current
        return stable

    async def _canary_has_soaked(self, digest: str) -> bool:
        """Has this digest been healthy across the canary fleet long enough?

        Three rules, and the third is the one that keeps a rollout from
        deadlocking:

        1. A canary runtime that is `unhealthy` or `failed` **on this digest**
           blocks the promotion. That is the whole point of a canary — the fleet
           does not follow a build that broke the workspaces that took it first.
        2. Otherwise it has soaked once some canary runtime has been sitting on
           it, ready or asleep, for `app_runtime_canary_soak_hours`. Asleep
           counts: a runtime that served and then idled out is evidence the build
           works, and excluding it would stall promotions in any deployment whose
           canary tenants are quiet.
        3. **No canary workspaces at all means nothing to wait for.** A
           deployment that never labelled one has no canary programme, and
           holding every rollout forever waiting for a fleet that does not exist
           would be a footgun rather than a control.

        Cached for one health interval. The verdict paces a rollout; it is not a
        security decision, and recomputing it for every held workspace on every
        tick would make a promotion window O(workspaces²) in queries. The cost of
        the cache is that a rollout can start up to one interval late, which is
        a minute against a soak measured in hours.
        """
        soak_s = max(0.0, float(self._settings.app_runtime_canary_soak_hours)) * 3600.0
        now = time.monotonic()
        cached = self._soak_cache.get(digest)
        if cached is not None and now - cached[0] < self._settings.app_runtime_health_interval_s:
            return cached[1]

        cutoff = datetime.now(UTC) - timedelta(seconds=soak_s)
        blocked = False
        soaked = False
        canary_rows = 0
        async with self._engine.begin() as conn:
            for workspace_id in await self._workspaces(conn):
                await set_tenant(conn, workspace_id)
                row = (
                    await conn.execute(
                        text(
                            "SELECT status, image_digest, status_since FROM workspace_runtimes"
                            " WHERE workspace_id = :ws AND release_channel = :channel"
                        ),
                        {"ws": workspace_id, "channel": CHANNEL_CANARY},
                    )
                ).first()
                if row is None:
                    continue
                canary_rows += 1
                if row.image_digest != digest:
                    continue
                if row.status in (STATUS_UNHEALTHY, STATUS_FAILED):
                    blocked = True
                elif row.status in (STATUS_READY, STATUS_SLEEPING) and row.status_since <= cutoff:
                    soaked = True

        verdict = False if blocked else (soaked or canary_rows == 0)
        self._soak_cache[digest] = (now, verdict)
        return verdict

    async def _apply(
        self, runtime: WorkspaceRuntime, secret: SecretObservation | None = None
    ) -> None:
        provisioner = self._provisioner
        if provisioner is None:  # pragma: no cover - guarded by `_needs_apply`
            return
        await provisioner.ensure(
            RuntimePlan(
                workspace_id=runtime.workspace_id,
                namespace=self._settings.app_runtime_namespace,
                image_digest=await self._desired_digest(runtime),
                cpu_millis=runtime.cpu_millis,
                memory_mb=runtime.memory_mb,
                idle_gc_seconds=runtime.idle_gc_seconds,
                mtls_secret=_mtls_secret_name(runtime.workspace_id),
                mtls_version=(secret.resource_version if secret else None) or "",
                # The pod is told its own port and nothing about anyone else's.
                # Its NetworkPolicy is what enforces that, and it is rendered
                # from exactly this value — which is why the port belongs in the
                # chart and not only in a proxy env var.
                egress_host=self._egress_host(),
                egress_port=runtime.egress_port if self._egress_host() else 0,
                egress_namespace=self._settings.app_runtime_control_plane_namespace,
            )
        )

    def _egress_host(self) -> str:
        """The gateway's Service name, or empty where this deployment has none.

        Tied to the presence of the *gateway reconciler*, not to a setting of
        its own: pointing a tenant pod at a gateway nobody is writing policy
        into would give it one permitted destination that refuses everything,
        which is worse than the honest no-egress default because it looks
        configured.
        """
        if self._egress is None:
            return ""
        return gateway_host(namespace=self._settings.app_runtime_control_plane_namespace)

    async def _provision_failed(
        self, runtime: WorkspaceRuntime, reason: str, endpoint: str | None
    ) -> RuntimeReconcileResult:
        """Still coming up, or out of patience.

        `failed` exists so that "provisioning" cannot mean "forever". A tenant
        told their runtime is starting for an hour has been told nothing; a
        tenant told it failed, with the reason, can act — and so can the
        operator whose alert fires on the status rather than on its age.
        """
        stuck_for = datetime.now(UTC) - runtime.status_since
        if stuck_for.total_seconds() < self._settings.app_runtime_provision_timeout_s:
            # Still within its patience: keep the status it already has, so a
            # wake that is taking its time is not reported as a fresh install.
            keep = STATUS_WAKING if runtime.status == STATUS_WAKING else STATUS_PROVISIONING
            return await self._record(runtime, status=keep, reason=reason, endpoint=endpoint)
        # Out of patience, and *where* it lands matters. A provision that never
        # succeeded ends in `failed`: there may be nothing there, and an operator
        # has to look. A wake that never landed ends in `unhealthy`: the runtime
        # exists and was working an hour ago, so the next tick rolls it rather
        # than writing it off.
        terminal = STATUS_UNHEALTHY if runtime.status == STATUS_WAKING else STATUS_FAILED
        return await self._record(runtime, status=terminal, reason=reason, endpoint=endpoint)

    def _endpoint_for(self, workspace_id: str) -> str | None:
        """The address this control plane's own chart would answer on, or `None`
        where it installs nothing — a deployment that did not provision a pod has
        no business inventing an address for one, and `None` is what the resolver
        already treats as a refusal."""
        if self._provisioner is None:
            return None
        return runtime_endpoint(workspace_id, namespace=self._settings.app_runtime_namespace)

    # --- the ledger --------------------------------------------------------

    async def _record(
        self,
        runtime: WorkspaceRuntime,
        *,
        status: str,
        reason: str | None,
        endpoint: str | None,
        observed: RuntimeObservation | None = None,
        secret: SecretObservation | None = None,
    ) -> RuntimeReconcileResult:
        changed = runtime.status != status
        isolation = observed.isolation if observed is not None else runtime.isolation
        # Since the floor stopped being a health condition these two can move
        # independently: emptying `TAMTREE_APP_RUNTIME_RUNTIME_CLASS` reinstalls
        # every pod below the floor without any of them leaving `ready`, and the
        # entitlement goes away across the whole deployment with no status
        # transition anywhere. Watching only `changed` would let that happen
        # unrecorded, which is the exact silence `_audit_flip` exists to break.
        admitted = admits_code(status, isolation)
        was_admitted = admits_code(runtime.status, runtime.isolation)
        written = await self._write(
            runtime,
            status=status,
            reason=reason,
            endpoint=endpoint,
            observed=observed,
            secret=secret,
        )
        if not written:
            # Nothing was recorded, so there is no flip to log or audit.
            return self._moved(runtime)
        if changed:
            logger.info(
                "app runtime for workspace %s: %s -> %s (%s)",
                runtime.workspace_id,
                runtime.status,
                status,
                reason or "healthy",
            )
        if changed or admitted != was_admitted:
            await self._audit_flip(runtime, status=status, reason=reason, isolation=isolation)
        if (changed or admitted != was_admitted) and admits_work(status) and not admitted:
            # Healthy and below the floor: the state a deployment asks for when
            # it declares its cluster single-tenant, and one an operator should
            # never first learn about from a refused step. On the transition
            # only — it is the standing condition of such a deployment, so
            # logging it every tick would be noise per workspace per minute.
            logger.warning(
                "app runtime for workspace %s is %s but below the isolation floor "
                "(%s); Apps run here, code_node does not",
                runtime.workspace_id,
                status,
                isolation_shortfall(isolation),
            )
        return RuntimeReconcileResult(
            workspace_id=runtime.workspace_id, status=status, changed=changed, reason=reason
        )

    async def _audit_flip(
        self,
        runtime: WorkspaceRuntime,
        *,
        status: str,
        reason: str | None,
        isolation: dict[str, Any] | None,
    ) -> None:
        """The per-workspace flip, written down when it happens.

        The lift is deliberately never cached — admission re-evaluates it on
        every publish and every Run Code — which makes it a *query*, and a query
        leaves no trace. So a workspace can stop being allowed to run code at
        14:03 and nothing anywhere says so; the next publish just fails, and the
        person reading the 403 has no way to learn when or why the ground moved.
        This is the other half: the transition is an **event**, and this
        reconciler is the only component that sees a transition rather than a
        state.

        Written only when the row crosses the boundary admission actually cares
        about — not on every status change. `ready → sleeping` is a scale-to-zero
        and admission lifts for both, so auditing it would fill the log with
        movement that changes nothing about who may run code. `ready →
        unhealthy` is the entitlement going away, and that is the row worth
        keeping.

        Entitlement is deliberately not consulted. That half is the plan's, it
        is the gate's to answer, and it can change without anything happening in
        a cluster; this row records what the *runtime* did, which is the half
        the App Runtime is responsible for and the half nobody else observes.

        Best-effort by construction: the audit row shares the transaction with
        nothing, and a failure to write it must not turn a correct observation
        into a failed reconcile that gets retried against a cluster that is fine.
        """
        was = admits_code(runtime.status, runtime.isolation)
        now = admits_code(status, isolation)
        if was == now:
            return
        # A runtime that stops admitting code *while healthy* has no status
        # reason to offer — the refusal is the floor's, not the pod's. Writing
        # the row with a null reason would leave the reader exactly where they
        # were before this audit existed: knowing the entitlement went, not why.
        detail = reason or (None if now else isolation_shortfall(isolation))
        try:
            async with self._scoped(runtime.workspace_id) as conn:
                await record_audit(
                    conn,
                    WorkspaceContext(
                        workspace_id=runtime.workspace_id,
                        principal="system:engine",
                        role=None,
                        scopes=[],
                    ),
                    action="app_runtime.code_admitted" if now else "app_runtime.code_refused",
                    target_type="app_runtime",
                    target_id=runtime.workspace_id,
                    metadata={
                        "from_status": runtime.status,
                        "to_status": status,
                        # The operator-legible sentence the admin surface shows,
                        # so the audit row and the panel agree on the why.
                        "reason": detail,
                    },
                )
        except SQLAlchemyError:
            logger.warning(
                "app runtime flip for workspace %s could not be audited", runtime.workspace_id
            )

    async def _write(
        self,
        runtime: WorkspaceRuntime,
        *,
        status: str,
        reason: str | None = None,
        endpoint: str | None = None,
        observed: RuntimeObservation | None = None,
        secret: SecretObservation | None = None,
    ) -> bool:
        """The observed columns, and only ever those, and only if the row is
        still the one this reconcile read. Returns whether it was.

        The condition is `(status, status_since)`: every status change outside
        this class (release, re-request, wake) moves `status_since`, so a match
        means nobody else decided anything about this runtime since `_load`.

        `status_since` moves when the status does and not otherwise — that is
        what makes it answer "how long has this been stuck", which `updated_at`
        (which moves every tick) cannot. `last_health_at` is stamped only when
        the pod actually answered: a probe that timed out has not told us
        anything about the isolation floor, and leaving the old timestamp would
        make an unreachable runtime look freshly verified.
        """
        params: dict[str, Any] = {
            "ws": runtime.workspace_id,
            "status": status,
            "reason": reason,
            "endpoint": endpoint,
            "seen_status": runtime.status,
            "seen_since": runtime.status_since,
        }
        sets = [
            "status = :status",
            "status_reason = :reason",
            "endpoint = :endpoint",
            "updated_at = now()",
            "status_since = CASE WHEN status = :status THEN status_since ELSE now() END",
        ]
        if secret is not None and secret.resource_version is not None:
            # Only what was actually read. A Secret that could not be reached
            # tells us nothing about which version the pod is mounting, and
            # blanking the column would make the next tick roll the pod to
            # rediscover a fact it already had.
            sets.append("mtls_resource_version = :mtls_version")
            params["mtls_version"] = secret.resource_version
        if observed is not None and observed.error is None:
            sets += [
                "contract_version = :contract",
                "agent_version = :agent",
                "isolation = CAST(:isolation AS jsonb)",
                "last_health_at = now()",
            ]
            params |= {
                "contract": observed.contract_version,
                "agent": observed.agent_version,
                "isolation": json.dumps(observed.isolation),
            }
        async with self._scoped(runtime.workspace_id) as conn:
            result = await conn.execute(
                text(
                    f"UPDATE workspace_runtimes SET {', '.join(sets)} WHERE workspace_id = :ws"
                    " AND status = :seen_status AND status_since = :seen_since"
                ),
                params,
            )
        return bool(result.rowcount)

    def _moved(self, runtime: WorkspaceRuntime) -> RuntimeReconcileResult:
        """The row changed under this reconcile (a release, a re-request, a
        wake). Nothing was written; the next tick starts from the new row."""
        logger.info(
            "app runtime for workspace %s changed during reconcile (was %s); left to the next tick",
            runtime.workspace_id,
            runtime.status,
        )
        return RuntimeReconcileResult(
            workspace_id=runtime.workspace_id, status=runtime.status, changed=False, reason=_MOVED
        )

    async def _load(self, workspace_id: str) -> WorkspaceRuntime | None:
        async with self._scoped(workspace_id) as conn:
            return await load_runtime(conn, workspace_id)

    async def _reload(self, runtime: WorkspaceRuntime) -> WorkspaceRuntime:
        """Re-read after a status write, so the rest of the reconcile compares
        against what the row now says rather than against the snapshot it was
        entered with — `status_since` in particular, which the provisioning
        timeout is measured from."""
        return await self._load(runtime.workspace_id) or runtime

    @asynccontextmanager
    async def _scoped(self, workspace_id: str) -> AsyncIterator[AsyncConnection]:
        """One workspace-scoped transaction. RLS — not a WHERE clause someone
        could forget — is what keeps another tenant's row out of reach."""
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            yield conn


def build_workspace_runtime_reconciler(
    engine: AsyncEngine, *, settings: Settings, credentials: Any | None = None
) -> PgWorkspaceRuntimeReconciler:
    """Worker boot's one call.

    The provisioner is present only when a chart is configured. That is the
    difference between "this deployment owns a fleet of tenant runtimes" and
    "something else owns the one runtime there is" (Compose, a `kind` cluster, a
    test), and it is a difference worth expressing as the absence of the
    component rather than as a flag inside it — an absent provisioner cannot be
    called by mistake.
    """
    chart = (settings.app_runtime_chart or "").strip()
    provisioner: RuntimeProvisioner | None = None
    if chart:
        provisioner = HelmRuntimeProvisioner(
            chart,
            helm_bin=settings.app_runtime_helm_bin,
            runtime_class=settings.app_runtime_runtime_class,
        )
    return PgWorkspaceRuntimeReconciler(
        engine,
        settings=settings,
        provisioner=provisioner,
        probe=GrpcRuntimeProbe(credentials=credentials),
        egress=build_egress_gateway_reconciler(engine, settings=settings),
        # Tied to the chart being configured, like the provisioner: a
        # control plane that installs nothing owns no Secret to inspect, and
        # reporting a shortfall it cannot fix would take a working self-host
        # runtime away for a Secret somebody else manages.
        secrets=KubectlSecretInspector(kubectl_bin=settings.app_runtime_kubectl_bin)
        if chart
        else None,
    )


class RuntimeWaker:
    """The other half: bring a scaled-to-zero runtime back, on demand.

    This is the one piece of actuation that does **not** belong to the sweep.
    Waking is on the critical path of a user's step — someone clicked Run and is
    watching — and a reconcile tick is a minute wide. Waiting for one would make
    the cost saving visible as a minute of nothing happening, which is exactly
    the trade scale-to-zero was not making. So the resolver holds this: one verb, one
    direction, and no ability to create, roll or destroy anything.

    It reports serving by dialing `Health` itself rather than by waiting for the
    row to say `ready`. The row is the reconciler's to write and its next tick
    will write it; the dispatch waiting on that would add up to a minute to every
    cold start for a fact this object has already established.
    """

    def __init__(
        self,
        provisioner: RuntimeProvisioner,
        probe: RuntimeProbe,
        *,
        namespace: str,
        timeout_s: float = 90.0,
        poll_interval_s: float = 1.0,
    ) -> None:
        self._provisioner = provisioner
        self._probe = probe
        self._namespace = namespace
        # Generous, and bounded. A pod that has to pull an image onto a cold node
        # takes tens of seconds; past this the step fails with a reason, which is
        # better than holding a worker slot until the step's own timeout.
        self._timeout_s = timeout_s
        self._poll_interval_s = poll_interval_s

    async def __call__(self, workspace_id: str, endpoint: str) -> bool:
        if not endpoint:
            return False
        started = time.monotonic()
        try:
            await self._provisioner.scale(workspace_id, namespace=self._namespace, awake=True)
        except RuntimeError:
            logger.warning("app runtime wake failed to scale up for workspace %s", workspace_id)
            return False
        while time.monotonic() - started < self._timeout_s:
            observation = await self._probe.probe(endpoint)
            if observation.serving:
                logger.info(
                    "app runtime for workspace %s woke in %.1fs",
                    workspace_id,
                    time.monotonic() - started,
                )
                return True
            await asyncio.sleep(self._poll_interval_s)
        logger.warning(
            "app runtime for workspace %s did not wake within %.0fs", workspace_id, self._timeout_s
        )
        return False


def build_workspace_runtime_waker(
    *, settings: Settings, credentials: Any | None = None
) -> RuntimeWaker | None:
    """The dispatch path's waker, or `None` where nothing can be woken.

    `None` is not a degraded wake — it is a deployment with no way to bring a pod
    back, where a sleeping runtime is a failed step with a legible reason. That
    is the honest answer for self-host and for a control plane that provisions
    nothing, and it is why the absence is a `None` rather than a no-op object
    that would quietly return `False` forever.
    """
    chart = (settings.app_runtime_chart or "").strip()
    if not chart:
        return None
    return RuntimeWaker(
        HelmRuntimeProvisioner(
            chart,
            helm_bin=settings.app_runtime_helm_bin,
            runtime_class=settings.app_runtime_runtime_class,
        ),
        GrpcRuntimeProbe(credentials=credentials),
        namespace=settings.app_runtime_namespace,
        timeout_s=float(settings.app_runtime_wake_timeout_s),
    )

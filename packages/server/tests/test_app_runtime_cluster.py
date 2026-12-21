"""Batch 5's gate, the half no unit test can answer: a real cluster.

Everything else about the egress control plane is asserted against a fake helm.
That proves the plan this module renders is the plan it means to render, and a
rendered plan is worth exactly as much as the cluster's willingness to accept
it: `--set` where `--set-json` was needed loses hostnames silently, a chart's
`fail` fires only when a real helm templates it, and a NetworkPolicy written for
one port keeps a pod talking on another until something tries.

So these tests hand the *real* `HelmEgressGatewayProvisioner` a real chart and a
real kube context, and then ask the tenant's own pod what it can reach:

* **the gateway is installed from a plan the control plane rendered** — ports
  from the sequence, allowlists from `code_egress_policies` — and the tenant
  egresses on the port the sequence gave it, is refused a host outside its
  allowlist, and cannot use its neighbour's port;
* **the mTLS Secret carries the workspace label cert-manager was asked for**.
  That check is the whole basis of the ownership refusal, and until a
  real cert-manager honours `secretTemplate` it rests on documentation.

Both skip without a cluster rather than pass. Provision one with the runtime
repo's harness and export what it prints:

    eval "$(deploy/cluster/up.sh)"            # cluster, two tenants, two runtimes
    eval "$(deploy/cluster/cert-manager.sh)"  # only for the Secret test

`TAMTREE_ESCAPE_SUBSTRATE=k3s` provisions k3s instead of kind, and this file is
worth running on both: what it tests is a CNI honouring a NetworkPolicy the
chart declares, and the CNI is the thing that differs. Both have been run, and
they do not answer identically — kind drops a refused connection where k3s's
kube-router rejects it. Every assertion here treats those as the same fact, on
purpose, because they are.

    export TAMTREE_APP_RUNTIME_CHART=<tamtree-runtime checkout>/deploy/charts/workspace-runtime
    export TAMTREE_APP_RUNTIME_EGRESS_CHART=<tamtree-runtime checkout>/deploy/charts/egress-gateway
    uv run pytest packages/server/tests/test_app_runtime_cluster.py

⚠️ **This file leaves the cluster holding the policy the control plane
rendered**, on the ports the database allocated — which are not the ones
`up.sh` types by hand. That is the point of it, and it means the escape matrix
should be run *before* this file or after a fresh `up.sh`, not after it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.apps.runtime import load_runtime
from tamtree_server.apps.runtime_egress import (
    GATEWAY_RELEASE,
    HelmEgressGatewayProvisioner,
    PgEgressGatewayReconciler,
    gateway_host,
)
from tamtree_server.apps.runtime_reconciler import (
    MTLS_SECRET_KEYS,
    KubectlSecretInspector,
    runtime_release_name,
    secret_shortfall,
)
from tamtree_server.platform.settings import Settings

#: Exported by `deploy/cluster/up.sh`. Absent means no cluster was provisioned for
#: this run, and every test here skips — a suite that creates its own cluster is
#: a suite nobody runs locally, and one that passes without one is worse.
CONTEXT = os.environ.get("TAMTREE_ESCAPE_CONTEXT", "")
NAMESPACE = os.environ.get("TAMTREE_ESCAPE_NAMESPACE", "tamtree-runtimes")
CONTROL_PLANE_NS = os.environ.get("TAMTREE_APP_RUNTIME_CONTROL_PLANE_NAMESPACE", "tamtree")
EGRESS_CHART = os.environ.get("TAMTREE_APP_RUNTIME_EGRESS_CHART", "")
RUNTIME_CHART = os.environ.get("TAMTREE_APP_RUNTIME_CHART", "")
IMAGE = os.environ.get("TAMTREE_RUNTIME_IMAGE", "ghcr.io/tamtree-ai/tamtree-runtime-agent:dev")
ISSUER = os.environ.get("TAMTREE_RUNTIME_ISSUER", "")

#: The two tenants `up.sh` installed runtimes for. The database rows below carry
#: the same ids deliberately: the plan the control plane renders has to name the
#: pods that are actually running, or the listener it installs is for nobody.
WS_A = "11111111-1111-1111-1111-111111111111"
WS_B = "22222222-2222-2222-2222-222222222222"
#: A third tenant, for the cert-manager test only. It has no pod worth waiting
#: for — the Secret is the subject.
WS_C = "33333333-3333-3333-3333-333333333333"

ALLOWED_A = "example.com"
ALLOWED_B = "iana.org"

pytestmark = pytest.mark.skipif(
    not CONTEXT or shutil.which("kubectl") is None or shutil.which("helm") is None,
    reason="no cluster: run the runtime repo's deploy/cluster/up.sh and export what it prints",
)


def kubectl(*args: str, check: bool = True) -> str:
    return subprocess.run(
        ["kubectl", "--context", CONTEXT, *args],
        capture_output=True,
        text=True,
        check=check,
    ).stdout.strip()


def helm(*args: str) -> str:
    return subprocess.run(
        ["helm", "--kube-context", CONTEXT, *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def pod_of(workspace: str) -> str:
    name = kubectl(
        "-n",
        NAMESPACE,
        "get",
        "pod",
        "-l",
        f"tamtree.io/workspace-id={workspace}",
        "--field-selector=status.phase=Running",
        "-o",
        "jsonpath={.items[0].metadata.name}",
    )
    if not name:
        pytest.fail(f"workspace {workspace} has no running runtime pod — run deploy/cluster/up.sh")
    return name


#: Asked from *inside* the tenant container, over the network the tenant's code
#: has. Three answers are meaningfully different: `HTTP 200` (allowed and
#: reached), `HTTP 403` (the gateway's route table refused the host), and a
#: transport error (the pod never reached a gateway at all — what a port that is
#: not this tenant's looks like from here, because the NetworkPolicy drops it in
#: the kernel before Envoy is ever asked).
_FETCH = """
import re, urllib.error, urllib.request
opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({{"http": {proxy!r}, "https": {proxy!r}}})
)
try:
    print("HTTP %d" % opener.open({url!r}, timeout={timeout}).status)
except urllib.error.HTTPError as exc:
    print("HTTP %d" % exc.code)
except Exception as exc:
    tunnel = re.search(r"Tunnel connection failed: (\\d+)", str(exc))
    print("HTTP " + tunnel.group(1) if tunnel else type(exc).__name__)
"""


def fetch_via_gateway(workspace: str, port: int, url: str, *, timeout: int = 20) -> str:
    proxy = f"http://{gateway_host(namespace=CONTROL_PLANE_NS)}:{port}"
    return kubectl(
        "-n",
        NAMESPACE,
        "exec",
        pod_of(workspace),
        "-c",
        "agent",
        "--",
        "python3",
        "-c",
        _FETCH.format(proxy=proxy, url=url, timeout=timeout),
    )


# --- the database the control plane reads -------------------------------------


async def _workspace(admin_engine: AsyncEngine, workspace_id: str) -> str:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"
                " ON CONFLICT (id) DO NOTHING"
            ),
            {"id": workspace_id, "s": f"ws-{workspace_id[:8]}"},
        )
    return workspace_id


async def _runtime(admin_engine: AsyncEngine, workspace_id: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_runtimes (workspace_id, status) VALUES (:ws, 'ready')"
                " ON CONFLICT (workspace_id) DO NOTHING"
            ),
            {"ws": workspace_id},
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


async def _port(engine: AsyncEngine, workspace_id: str) -> int:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        runtime = await load_runtime(conn, workspace_id)
    assert runtime is not None
    return runtime.egress_port


# --- the cluster --------------------------------------------------------------


def installed_port(workspace: str) -> int:
    """The port this tenant's release is currently installed with — the one its
    NetworkPolicy permits and its proxy variables name."""
    values = json.loads(
        helm("get", "values", runtime_release_name(workspace), "-n", NAMESPACE, "-o", "json")
    )
    return int(((values.get("egress") or {}).get("gateway") or {}).get("port") or 0)


def move_tenant_to(workspace: str, port: int) -> None:
    """Re-install the tenant's runtime on the port the control plane allocated.

    `--reset-then-reuse-values`, so everything else about the release is the
    harness's: this changes the one value under test and nothing about the pod.
    Not plain `--reuse-values` — that ignores the chart's own defaults, so a
    chart version that adds a value breaks every existing release's next
    upgrade, which is the bug the same flag carried on the wake path. In a hosted
    deployment the same value arrives through `HelmRuntimeProvisioner`, from the
    same column — this is the workspace half of the sweep, done by hand because
    the workspace half needs an image digest, a cert-manager issuer and a
    control-plane namespace that a laptop's harness has already settled.
    """
    helm(
        "upgrade",
        runtime_release_name(workspace),
        RUNTIME_CHART,
        "-n",
        NAMESPACE,
        "--reset-then-reuse-values",
        "--set",
        f"egress.gateway.port={port}",
        "--wait",
        "--timeout=180s",
    )


@pytest.fixture
def cluster_helm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the control plane's own helm at this cluster.

    `HELM_KUBECONTEXT` rather than a new `--kube-context` argument: in a hosted
    deployment the control plane runs *in* the cluster it drives and has one
    kubeconfig with one context, so a context flag would exist solely for this
    test — and a code path that only tests take is a code path production never
    proves.
    """
    if not EGRESS_CHART:
        pytest.skip("set TAMTREE_APP_RUNTIME_EGRESS_CHART to the egress-gateway chart")
    if not RUNTIME_CHART:
        pytest.skip("set TAMTREE_APP_RUNTIME_CHART to the workspace-runtime chart")
    monkeypatch.setenv("HELM_KUBECONTEXT", CONTEXT)


def _settings(**overrides: Any) -> Settings:
    return Settings(
        **{
            "TAMTREE_APP_RUNTIME_NAMESPACE": NAMESPACE,
            "TAMTREE_APP_RUNTIME_CONTROL_PLANE_NAMESPACE": CONTROL_PLANE_NS,
            **overrides,
        }
    )


async def test_the_gateway_is_installed_from_the_plan_the_control_plane_rendered(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, cluster_helm: None
) -> None:
    """The batch-5 gate, end to end: rows in Postgres become a tenant's one way
    out, and the tenant's own pod is what says so.

    Two decoy workspaces are allocated first, deliberately. The harness types
    its listener ports by hand; if the sequence handed A and B those same two
    numbers, every assertion below would pass with the pods still egressing on
    the ports a human chose, and the thing under test — that the *allocator* is
    what the cluster ends up enforcing — would never have been exercised.
    """
    for decoy in (str(uuid.uuid4()), str(uuid.uuid4())):
        await _runtime(admin_engine, await _workspace(admin_engine, decoy))

    await _runtime(admin_engine, await _workspace(admin_engine, WS_A))
    await _runtime(admin_engine, await _workspace(admin_engine, WS_B))
    await _policy(admin_engine, WS_A, [ALLOWED_A])
    await _policy(admin_engine, WS_B, [ALLOWED_B])
    port_a = await _port(admin_engine, WS_A)
    port_b = await _port(admin_engine, WS_B)
    previous_a = installed_port(WS_A)

    reconciler = PgEgressGatewayReconciler(
        engine_role_engine,
        HelmEgressGatewayProvisioner(
            EGRESS_CHART,
            namespace=CONTROL_PLANE_NS,
            runtime_namespace=NAMESPACE,
            timeout_s=180.0,
        ),
        settings=_settings(),
    )

    result = await reconciler.reconcile_egress()

    assert result.applied is True
    # `--atomic --wait` means a returning helm is a gateway that rolled and came
    # back up, not one that was merely asked to.
    envoy = kubectl("-n", CONTROL_PLANE_NS, "get", "configmap", GATEWAY_RELEASE, "-o", "json")
    config = json.loads(envoy)["data"]["envoy.yaml"]
    assert f"port_value: {port_a}" in config
    assert f"port_value: {port_b}" in config
    assert ALLOWED_A in config and ALLOWED_B in config

    move_tenant_to(WS_A, port_a)
    move_tenant_to(WS_B, port_b)

    # Allowed, on the port the sequence gave this tenant.
    assert fetch_via_gateway(WS_A, port_a, f"http://{ALLOWED_A}/") == "HTTP 200"
    # Refused by the route table: `iana.org` is on B's allowlist, not A's, and
    # the allowlist the gateway applies is chosen by the port the request
    # arrived on.
    assert fetch_via_gateway(WS_A, port_a, f"http://{ALLOWED_B}/") == "HTTP 403"
    # B's port from A's pod: dropped by A's NetworkPolicy before Envoy is asked,
    # which is what makes the port an identity rather than a label.
    assert not fetch_via_gateway(WS_A, port_b, f"http://{ALLOWED_B}/").startswith("HTTP")
    if previous_a and previous_a != port_a:
        # And the port it *used* to hold stopped working when the allocation
        # moved — the policy travelled with the pod, not just the config.
        assert not fetch_via_gateway(WS_A, previous_a, f"http://{ALLOWED_A}/").startswith("HTTP")

    # A steady fleet costs the cluster nothing: the gateway is on the path of
    # every tenant's egress, and re-applying rolls it.
    assert (await reconciler.reconcile_egress()).applied is False


# --- The Secret the pod mounts ------------------------------------------


@pytest.fixture
def cert_manager_runtime() -> Iterator[str]:
    """A runtime installed the way a hosted deployment installs one: with
    cert-manager issuing its identity, rather than an openssl-minted Secret the
    harness labelled itself. Yields the Secret's name."""
    if not RUNTIME_CHART:
        pytest.skip("set TAMTREE_APP_RUNTIME_CHART to the workspace-runtime chart")
    if not ISSUER:
        pytest.skip("no issuer: run the runtime repo's deploy/cluster/cert-manager.sh")
    release = runtime_release_name(WS_C)
    secret = f"{release}-tls"
    helm(
        "upgrade",
        "--install",
        release,
        RUNTIME_CHART,
        "-n",
        NAMESPACE,
        "--set",
        f"workspace.id={WS_C}",
        "--set",
        f"image.repository={IMAGE.rsplit(':', 1)[0]}",
        "--set",
        f"image.tag={IMAGE.rsplit(':', 1)[1]}",
        "--set",
        "image.pullPolicy=Never",
        "--set",
        "isolation.runtimeClass=",
        "--set",
        f"mtls.secretName={secret}",
        "--set",
        "mtls.certManager.issuerRef.kind=ClusterIssuer",
        "--set",
        f"mtls.certManager.issuerRef.name={ISSUER}",
        "--timeout=180s",
    )
    # The Certificate, not the Deployment: the pod's readiness is a different
    # test's subject, and waiting for it here would make a slow image pull look
    # like a PKI failure.
    kubectl(
        "-n", NAMESPACE, "wait", "--for=condition=Ready", f"certificate/{release}", "--timeout=120s"
    )
    try:
        yield secret
    finally:
        helm("uninstall", release, "-n", NAMESPACE, "--ignore-not-found")


@pytest.fixture
def kubeconfig(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """`KubectlSecretInspector` shells `kubectl` with no context of its own —
    in a hosted deployment it has one kubeconfig and one context, for the same
    reason the helm fixture above gives. So the context is set the way the
    environment sets it."""
    path = tmp_path_factory.mktemp("kubeconfig") / "config"
    path.write_text(
        subprocess.run(
            ["kubectl", "config", "view", "--raw", "--minify", "--context", CONTEXT],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    monkeypatch.setenv("KUBECONFIG", str(path))


async def test_cert_manager_labels_the_secret_it_issues(
    cert_manager_runtime: str, kubeconfig: None
) -> None:
    """The ownership check reads a label, because a name proves nothing — two
    releases can be made to name one Secret, and one workspace's pod serving
    another's identity is the single failure mTLS exists to prevent.

    cert-manager copies **nothing** from a Certificate's labels onto the Secret
    it issues; only what `secretTemplate` names. The chart asks for the
    workspace label explicitly, and this is the run that observes cert-manager
    honouring the request.
    """
    observation = await KubectlSecretInspector().inspect(cert_manager_runtime, namespace=NAMESPACE)

    assert observation.found is True
    assert observation.workspace_id == WS_C
    # Exactly the three Envoy reads, from a Secret nothing in this test wrote:
    # the "no material beyond the runtime's own identity" half of the floor,
    # against a real issuer rather than a fixture.
    assert observation.keys == MTLS_SECRET_KEYS
    # What the pod annotation is fed from, so a rotation rolls the pod that
    # mounted the old chain.
    assert observation.resource_version


async def test_the_floor_is_met_and_another_workspace_is_refused(
    cert_manager_runtime: str, kubeconfig: None
) -> None:
    """Both directions of the same check, on the same real Secret: this
    workspace's runtime is admitted, and the shortfall a mis-issued identity
    would produce is the refusal, not a warning."""
    observation = await KubectlSecretInspector().inspect(cert_manager_runtime, namespace=NAMESPACE)

    assert (
        secret_shortfall(observation, workspace_id=WS_C, secret_name=cert_manager_runtime) is None
    )
    other = secret_shortfall(observation, workspace_id=WS_A, secret_name=cert_manager_runtime)
    assert other == "its mTLS Secret was issued for a different workspace"

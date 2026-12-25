"""The Kubernetes substrate: per step, two NetworkPolicies, one proxy pod and
one tool pod in the Toolbox namespace, over the API server's REST API.

The agent runs as a Deployment whose ServiceAccount has a Role in that one
namespace (pods, pod logs and NetworkPolicies; nothing else), and calls the API
server with its in-cluster token over `httpx`: there is no Kubernetes client
dependency. The chart renders the namespace's standing policies: deny
everything in both directions, and let proxy pods reach DNS and the internet
except the private, link-local and metadata ranges. Per step this module adds:

- `<step>-tool`: the tool pod may reach only its own proxy pod, on 3128;
- `<step>-proxy`: the proxy pod accepts only its own tool pod, on 3128.

The tool pod gets the same floor as on Docker, written out here and not taken
from the request: `nobody`, a read-only root, `/tmp` as a small memory-backed
`emptyDir`, no capabilities, no privilege escalation, the `RuntimeDefault`
seccomp profile, no service account token, no service links, requests equal to
limits, and the cluster's sandboxed runtime class when one is configured. It
reaches the proxy as `proxy`, through a host alias to the proxy pod's IP, and
its DNS points at nothing, so it has no resolver and no Service to find.

Two differences from Docker, both stated in the docs: the pod log API merges
stdout and stderr, so the output is split by line (a line that starts with
`{` is output, anything else is the stderr tail); and Kubernetes has no
per-pod pid limit (the kubelet's `podPidsLimit` is node-wide).

NetworkPolicy binds only where the CNI enforces it. Nothing here checks that.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import ssl
import time
from collections.abc import Generator, Mapping
from pathlib import Path
from typing import Any

import httpx

from tamtree_runner.toolbox.proxy import CONFIG_ENV, PROXY_PORT, READY_LINE
from tamtree_runner.toolbox.substrate import (
    LABEL,
    LABEL_STEP,
    PROXY_MEMORY_MB,
    TMPFS_MB,
    StepOutcome,
    StepSpec,
    SubstrateError,
    tail,
)

SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
#: `nobody`, as on Docker.
NONROOT_UID = 65534
_PROXY_ALIAS = "proxy"
_MB = 1024 * 1024
#: Scheduling and pulling an image is not the tool's time: the step's time
#: limit starts when its container is running. Past this, the pod never
#: started and the substrate reports it.
START_ALLOWANCE_S = 300.0
#: How often the agent looks at a pod it is waiting on.
POLL_S = 0.5


class _TokenAuth(httpx.Auth):
    """The projected service-account token rotates on disk; read it per request."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        request.headers["Authorization"] = f"Bearer {self._path.read_text().strip()}"
        yield request


def in_cluster_client(
    env: Mapping[str, str] | None = None, *, account_dir: Path = SERVICE_ACCOUNT_DIR
) -> httpx.AsyncClient:
    environ = env if env is not None else os.environ
    host = environ.get("KUBERNETES_SERVICE_HOST")
    port = environ.get("KUBERNETES_SERVICE_PORT", "443")
    token = account_dir / "token"
    if not host or not token.exists():
        raise SystemExit(
            "TAMTREE_TOOLBOX_SUBSTRATE=kubernetes needs to run in a pod with a"
            " service account token (KUBERNETES_SERVICE_HOST and"
            f" {token} were not found)"
        )
    if ":" in host:
        host = f"[{host}]"
    context = ssl.create_default_context(cafile=str(account_dir / "ca.crt"))
    return httpx.AsyncClient(
        base_url=f"https://{host}:{port}", verify=context, auth=_TokenAuth(token), timeout=30.0
    )


def _floor_security_context() -> dict[str, Any]:
    return {
        "runAsNonRoot": True,
        "runAsUser": NONROOT_UID,
        "runAsGroup": NONROOT_UID,
        "readOnlyRootFilesystem": True,
        "allowPrivilegeEscalation": False,
        "privileged": False,
        "capabilities": {"drop": ["ALL"]},
        "seccompProfile": {"type": "RuntimeDefault"},
    }


def floor_pod(
    *,
    name: str,
    labels: dict[str, str],
    image: str,
    args: list[str],
    env: dict[str, str],
    memory_mb: int,
    cpus: float,
    deadline_s: int,
    runtime_class: str | None,
    host_aliases: list[dict[str, Any]] | None = None,
    resolver: bool = False,
    port: int | None = None,
) -> dict[str, Any]:
    """The pod every Toolbox container runs in. Nothing in a request reaches it
    except the limits, which the agent has already capped at the manifest's.

    `resolver` is false for the tool: its DNS points at `127.0.0.1`, where
    nothing answers, so a lookup fails at once instead of timing out."""
    limits = {"memory": f"{memory_mb}Mi", "cpu": f"{int(cpus * 1000)}m"}
    container: dict[str, Any] = {
        "name": "main",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "args": list(args),
        "env": [{"name": key, "value": value} for key, value in env.items()],
        "resources": {"requests": dict(limits), "limits": dict(limits)},
        "securityContext": _floor_security_context(),
        "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],
    }
    if port is not None:
        container["ports"] = [{"containerPort": port, "protocol": "TCP"}]
    spec: dict[str, Any] = {
        "restartPolicy": "Never",
        "activeDeadlineSeconds": deadline_s,
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "hostNetwork": False,
        "hostPID": False,
        "hostIPC": False,
        "terminationGracePeriodSeconds": 0,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": NONROOT_UID,
            "runAsGroup": NONROOT_UID,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [container],
        "volumes": [
            {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": f"{TMPFS_MB}Mi"}}
        ],
    }
    if not resolver:
        spec["dnsPolicy"] = "None"
        spec["dnsConfig"] = {"nameservers": ["127.0.0.1"]}
    if host_aliases:
        spec["hostAliases"] = host_aliases
    if runtime_class:
        spec["runtimeClassName"] = runtime_class
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "labels": labels},
        "spec": spec,
    }


def step_policies(step_key: str, labels: dict[str, str]) -> list[dict[str, Any]]:
    """The two per-step NetworkPolicies: tool → its proxy, and nothing else in
    or out of either pod beyond what the namespace's standing policies allow."""

    def selector(role: str) -> dict[str, Any]:
        return {"matchLabels": {LABEL: role, LABEL_STEP: step_key}}

    port = [{"protocol": "TCP", "port": PROXY_PORT}]
    meta = {**labels, LABEL: "policy", LABEL_STEP: step_key}
    return [
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": f"{step_key}-tool", "labels": meta},
            "spec": {
                "podSelector": selector("tool"),
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [],
                "egress": [{"to": [{"podSelector": selector("proxy")}], "ports": port}],
            },
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": f"{step_key}-proxy", "labels": meta},
            "spec": {
                "podSelector": selector("proxy"),
                "policyTypes": ["Ingress"],
                "ingress": [{"from": [{"podSelector": selector("tool")}], "ports": port}],
            },
        },
    ]


def split_log(raw: str) -> tuple[str, str]:
    """`(stdout, stderr)` from a merged pod log: a manifest's output is JSONL,
    so a line that starts with `{` is output and anything else is not."""
    out: list[str] = []
    err: list[str] = []
    for line in raw.splitlines(keepends=True):
        (out if line.lstrip().startswith("{") else err).append(line)
    return "".join(out), "".join(err)


class KubernetesSubstrate:
    name = "kubernetes"

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        namespace: str,
        proxy_image: str,
        runtime_class: str | None = None,
        start_allowance_s: float = START_ALLOWANCE_S,
        poll_s: float = POLL_S,
        proxy_ready_timeout_s: float = START_ALLOWANCE_S,
    ) -> None:
        self._client = client
        self._ns = namespace
        self._proxy_image = proxy_image
        self._runtime_class = runtime_class or None
        self._start_allowance_s = start_allowance_s
        self._poll_s = poll_s
        self._proxy_ready_timeout_s = proxy_ready_timeout_s

    # -- the API server, narrowly -------------------------------------------

    @property
    def _pods(self) -> str:
        return f"/api/v1/namespaces/{self._ns}/pods"

    @property
    def _policies(self) -> str:
        return f"/apis/networking.k8s.io/v1/namespaces/{self._ns}/networkpolicies"

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise SubstrateError(f"the Kubernetes API server is not reachable: {error}") from error

    async def _ok(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        response = await self._call(method, path, **kwargs)
        if response.status_code >= 400:
            message = response.text[:300]
            with contextlib.suppress(ValueError):
                message = str(response.json().get("message", message))[:300]
            route = path.split("?")[0]
            raise SubstrateError(
                f"Kubernetes {method} {route} failed ({response.status_code}): {message}"
            )
        return response

    async def _pod(self, name: str) -> dict[str, Any]:
        return dict((await self._ok("GET", f"{self._pods}/{name}")).json())

    async def _log(self, name: str, *, limit: int) -> str:
        response = await self._ok(
            "GET",
            f"{self._pods}/{name}/log",
            params={"container": "main", "limitBytes": str(limit)},
        )
        return response.text

    async def _delete(self, path: str) -> None:
        with contextlib.suppress(httpx.HTTPError):
            await self._client.delete(path, params={"gracePeriodSeconds": "0"})

    # -- one step -----------------------------------------------------------

    def _labels(self, spec: StepSpec, role: str) -> dict[str, str]:
        return {**spec.labels, LABEL: role, LABEL_STEP: spec.step_key}

    async def _start_proxy(self, spec: StepSpec) -> str:
        """Create the proxy pod and wait until it says it is ready; its IP."""
        name = f"{spec.step_key}-proxy"
        body = floor_pod(
            name=name,
            labels=self._labels(spec, "proxy"),
            image=self._proxy_image,
            args=["toolbox-proxy"],
            env={CONFIG_ENV: spec.proxy_config},
            memory_mb=PROXY_MEMORY_MB,
            cpus=0.5,
            deadline_s=int(self._start_allowance_s) + spec.timeout_s + 60,
            runtime_class=self._runtime_class,
            resolver=True,
            port=PROXY_PORT,
        )
        await self._ok("POST", self._pods, json=body)
        deadline = time.monotonic() + self._proxy_ready_timeout_s
        while time.monotonic() < deadline:
            pod = await self._pod(name)
            status = pod.get("status", {})
            phase = status.get("phase")
            if phase in ("Succeeded", "Failed"):
                raise SubstrateError("the step's egress proxy exited before it was ready")
            _raise_if_unstartable(status, "the step's egress proxy")
            ip = status.get("podIP")
            if phase == "Running" and ip and READY_LINE in await self._log(name, limit=64 * 1024):
                return str(ip)
            await asyncio.sleep(self._poll_s)
        raise SubstrateError("the step's egress proxy did not start")

    async def _wait_tool(self, name: str, timeout_s: int) -> tuple[dict[str, Any], bool]:
        """Wait for the tool pod to finish; `(status, timed_out)`. The time
        limit counts from the container running, not from scheduling."""
        start_by = time.monotonic() + self._start_allowance_s
        stop_at: float | None = None
        while True:
            status = (await self._pod(name)).get("status", {})
            if status.get("phase") in ("Succeeded", "Failed"):
                return status, status.get("reason") == "DeadlineExceeded"
            _raise_if_unstartable(status, "the tool")
            running = "running" in _container_state(status)
            now = time.monotonic()
            if running and stop_at is None:
                stop_at = now + timeout_s
            if stop_at is not None and now >= stop_at:
                return status, True
            if stop_at is None and now >= start_by:
                raise SubstrateError("the tool's pod did not start in time")
            await asyncio.sleep(self._poll_s)

    async def run_step(self, spec: StepSpec) -> StepOutcome:
        tool_name = f"{spec.step_key}-tool"
        proxy_name = f"{spec.step_key}-proxy"
        pods: list[str] = []
        policies: list[str] = []
        try:
            env: dict[str, str] = {}
            aliases: list[dict[str, Any]] = []
            if spec.network:
                for policy in step_policies(spec.step_key, dict(spec.labels)):
                    await self._ok("POST", self._policies, json=policy)
                    policies.append(policy["metadata"]["name"])
                pods.append(proxy_name)
                proxy_ip = await self._start_proxy(spec)
                aliases = [{"ip": proxy_ip, "hostnames": [_PROXY_ALIAS]}]
                proxy_url = f"http://{_PROXY_ALIAS}:{PROXY_PORT}"
                env = {
                    key: proxy_url
                    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
                }
            body = floor_pod(
                name=tool_name,
                labels=self._labels(spec, "tool"),
                image=spec.image,
                args=list(spec.argv),
                env=env,
                memory_mb=spec.memory_mb,
                cpus=spec.cpus,
                # A backstop for a crashed agent: the pod dies on its own.
                deadline_s=int(self._start_allowance_s) + spec.timeout_s,
                runtime_class=self._runtime_class,
                host_aliases=aliases,
            )
            pods.append(tool_name)
            await self._ok("POST", self._pods, json=body)
            status, timed_out = await self._wait_tool(tool_name, spec.timeout_s)
            limit = spec.output_bytes + 64 * 1024
            raw = await self._log(tool_name, limit=limit)
            out, err = split_log(raw)
            exceeded = len(raw.encode()) >= limit or len(out.encode()) > spec.output_bytes
            terminated = _container_state(status).get("terminated") or {}
            proxy_log = ""
            if spec.network:
                proxy_log = await self._log(proxy_name, limit=2 * _MB)
            exit_code = terminated.get("exitCode")
            return StepOutcome(
                exit_code=None if timed_out or exit_code is None else int(exit_code),
                stdout=out.encode()[: spec.output_bytes].decode("utf-8", "ignore"),
                stderr_tail=tail(err),
                timed_out=timed_out,
                output_exceeded=exceeded,
                oom_killed=terminated.get("reason") == "OOMKilled",
                proxy_log=proxy_log,
            )
        finally:
            for pod in reversed(pods):
                await self._delete(f"{self._pods}/{pod}")
            for policy_name in policies:
                await self._delete(f"{self._policies}/{policy_name}")

    # -- housekeeping -------------------------------------------------------

    async def reap(self) -> int:
        removed = 0
        for collection in (self._pods, self._policies):
            listed = await self._ok("GET", collection, params={"labelSelector": LABEL})
            for item in listed.json().get("items", []):
                await self._delete(f"{collection}/{item['metadata']['name']}")
                removed += 1
        return removed

    async def health(self) -> dict[str, object]:
        # Listing pods proves the token, the Role and the namespace in one call.
        await self._ok("GET", self._pods, params={"limit": "1"})
        return {
            "substrate": self.name,
            "namespace": self._ns,
            "runtime_class": self._runtime_class,
        }


def _container_state(status: Mapping[str, Any]) -> dict[str, Any]:
    statuses = status.get("containerStatuses") or []
    return dict(statuses[0].get("state", {})) if statuses else {}


#: Waiting reasons that will not clear on their own.
_UNSTARTABLE = {
    "ErrImagePull",
    "ImagePullBackOff",
    "InvalidImageName",
    "CreateContainerConfigError",
    "CreateContainerError",
    "RunContainerError",
}


def _raise_if_unstartable(status: Mapping[str, Any], what: str) -> None:
    waiting = _container_state(status).get("waiting") or {}
    reason = waiting.get("reason")
    if reason in _UNSTARTABLE:
        message = str(waiting.get("message", ""))[:200]
        raise SubstrateError(f"{what} could not start ({reason}): {message}".rstrip(": "))

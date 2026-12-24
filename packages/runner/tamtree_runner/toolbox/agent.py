"""The Toolbox agent: the one process that holds a container substrate.

Workers reach it over an internal network (`POST /v1/runs`, `GET /healthz`)
with a bearer token. It trusts a request for what the engine admitted (the
Targets, the hosts to allow) and for nothing it can check itself:

- the image is named, and resolved among the images registered **on the
  agent's side** (`tamtree.toolbox_images`), each pinned by digest;
- the params are validated again against the image's `params_model`, and the
  argv is built here by the image's own `command`, never sent by the worker;
- the time limit is capped at the image's, and every other limit is the
  image's;
- the request has no field for mounts, devices, capabilities, the user or the
  network mode; the substrate's floor sets those.

So a compromised worker can make the agent run a vetted image under the floor,
which it could approximate itself, and nothing more: not an arbitrary image,
and not a container that can reach the host.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import importlib.metadata
import logging
import os
import time
from collections.abc import AsyncIterator, Iterable, Mapping
from typing import Any

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from tamtree_kernel.toolbox import ToolboxRunRequest, result_to_dict
from tamtree_plugin_sdk.groups import GROUP_TOOLBOX_IMAGES
from tamtree_plugin_sdk.toolbox import ToolboxImage, ToolboxResult

from tamtree_runner.toolbox.proxy import ProxyConfig, parse_egress_lines
from tamtree_runner.toolbox.substrate import StepOutcome, StepSpec, Substrate, SubstrateError

logger = logging.getLogger("tamtree.toolbox.agent")

#: Steps one agent runs at once; more wait their turn.
DEFAULT_MAX_CONCURRENT = 4
#: The proxy outlives the tool by this much, so the tool's last request is
#: not cut off by its own proxy's deadline.
PROXY_GRACE_S = 30
_MAX_BODY = 256 * 1024


class RequestRefused(ValueError):
    """A request the agent will not run; the sentence goes back to the worker."""


def plan_step(image: ToolboxImage, request: ToolboxRunRequest) -> StepSpec:
    """The one place a request becomes a container spec. Pure."""
    if image.network == "targets" and not request.allowed_hosts:
        raise RequestRefused(f"{image.name} needs the network and the request allows no hosts")
    try:
        params = image.params_model.model_validate(request.params)
    except ValidationError as error:
        raise RequestRefused(
            f"the {image.name} settings are not valid: {error.errors()[0]['msg']}"
        ) from error
    argv = image.command(params=params, hosts=list(request.targets))
    if not all(isinstance(arg, str) for arg in argv):
        raise RequestRefused(f"{image.name} built an argv that is not all strings")
    limits = image.limits
    timeout_s = max(1, min(int(request.timeout_s), limits.timeout_s))
    network = image.network == "targets"
    proxy = ProxyConfig(
        allowed=list(request.allowed_hosts),
        requests_per_s=min(float(request.requests_per_s), limits.requests_per_s),
        concurrency=max(1, min(int(request.concurrency), limits.concurrency)),
        deadline_s=timeout_s + PROXY_GRACE_S,
    )
    return StepSpec(
        step_key=request.step_key,
        image=image.image,
        argv=argv,
        network=network,
        proxy_config=proxy.to_env() if network else "",
        timeout_s=timeout_s,
        memory_mb=limits.memory_mb,
        cpus=limits.cpus,
        pids=limits.pids,
        output_bytes=limits.output_bytes,
        labels={"io.tamtree.workspace": request.workspace_id, "io.tamtree.run": request.run_id},
    )


def result_of(image: ToolboxImage, outcome: StepOutcome, duration_ms: int) -> ToolboxResult:
    egress = parse_egress_lines(outcome.proxy_log)
    common: dict[str, Any] = {
        "exit_code": outcome.exit_code,
        "duration_ms": duration_ms,
        "egress": egress,
        "stderr_tail": outcome.stderr_tail,
    }
    if outcome.timed_out:
        return ToolboxResult(
            ok=False, error=f"{image.name} ran past its time limit and was stopped.", **common
        )
    if outcome.oom_killed:
        return ToolboxResult(
            ok=False, error=f"{image.name} ran out of memory and was stopped.", **common
        )
    if outcome.output_exceeded:
        return ToolboxResult(
            ok=False, error=f"{image.name} wrote more output than a step may keep.", **common
        )
    if outcome.exit_code != 0:
        return ToolboxResult(
            ok=False, error=f"{image.name} exited with status {outcome.exit_code}.", **common
        )
    try:
        items = image.parse(outcome.stdout)
    except Exception as error:  # a parser fault is the image's, reported as the step's
        return ToolboxResult(
            ok=False, error=f"{image.name} output could not be read: {error}", **common
        )
    return ToolboxResult(ok=True, items=items, **common)


def load_images(
    provider: Iterable[importlib.metadata.EntryPoint] | None = None,
) -> dict[str, ToolboxImage]:
    """The images installed alongside the agent, from the toolbox group only."""
    from tamtree_kernel.registry import PluginRegistry

    registry = PluginRegistry()
    if provider is None:
        selected = list(importlib.metadata.entry_points().select(group=GROUP_TOOLBOX_IMAGES))
    else:
        selected = list(provider)
    registry.discover(lambda: selected)
    return registry.toolbox_images()


class ToolboxAgentService:
    def __init__(
        self,
        *,
        substrate: Substrate,
        images: Mapping[str, ToolboxImage],
        token: str | None,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
    ) -> None:
        self._substrate = substrate
        self._images = dict(images)
        self._token = token or ""
        self._slots = asyncio.Semaphore(max(1, max_concurrent))

    def authorized(self, header: str | None) -> bool:
        if not self._token:
            return True
        presented = (header or "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(presented.encode(), self._token.encode())

    async def run(self, request: ToolboxRunRequest) -> ToolboxResult:
        image = self._images.get(request.image)
        if image is None:
            raise RequestRefused(
                f"no Toolbox image called {request.image!r} is installed on the agent"
            )
        spec = plan_step(image, request)
        started = time.monotonic()
        async with self._slots:
            outcome = await self._substrate.run_step(spec)
        return result_of(image, outcome, int((time.monotonic() - started) * 1000))

    async def reap(self) -> None:
        """Remove what an earlier agent left behind. Run on the server's own
        event loop: a substrate's client pools connections bound to the loop
        that opened them."""
        removed = await self._substrate.reap()
        if removed:
            logger.warning("removed %d Toolbox objects left by an earlier agent", removed)

    def app(self, *, reap_on_start: bool = False) -> Starlette:
        @contextlib.asynccontextmanager
        async def lifespan(app: Starlette) -> AsyncIterator[None]:
            if reap_on_start:
                await self.reap()
            yield

        async def runs(request: Request) -> JSONResponse:
            if not self.authorized(request.headers.get("authorization")):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            body = await request.body()
            if len(body) > _MAX_BODY:
                return JSONResponse({"error": "request too large"}, status_code=413)
            try:
                run_request = ToolboxRunRequest.from_dict(await request.json())
                result = await self.run(run_request)
            except (RequestRefused, KeyError, TypeError, ValueError) as error:
                return JSONResponse({"error": str(error)}, status_code=422)
            except SubstrateError as error:
                logger.warning("toolbox step failed on the substrate: %s", error)
                return JSONResponse({"error": str(error)}, status_code=503)
            return JSONResponse(result_to_dict(result))

        async def healthz(request: Request) -> JSONResponse:
            try:
                report = await self._substrate.health()
            except SubstrateError as error:
                return JSONResponse({"ok": False, "error": str(error)}, status_code=503)
            return JSONResponse({"ok": True, "images": sorted(self._images), **report})

        return Starlette(
            routes=[Route("/v1/runs", runs, methods=["POST"]), Route("/healthz", healthz)],
            lifespan=lifespan,
        )


def build_substrate(env: Mapping[str, str]) -> Substrate:
    kind = env.get("TAMTREE_TOOLBOX_SUBSTRATE", "docker")
    proxy_image = env.get("TAMTREE_TOOLBOX_PROXY_IMAGE", "")
    if not proxy_image:
        raise SystemExit(
            "TAMTREE_TOOLBOX_PROXY_IMAGE is not set (the Tamtree image the proxy runs)"
        )
    if kind == "docker":
        from tamtree_runner.toolbox.docker import DEFAULT_SOCKET, DockerSubstrate, docker_client

        return DockerSubstrate(
            docker_client(env.get("TAMTREE_TOOLBOX_DOCKER_SOCKET", DEFAULT_SOCKET)),
            proxy_image=proxy_image,
            egress_network=env.get("TAMTREE_TOOLBOX_EGRESS_NETWORK", "tamtree-toolbox-egress"),
        )
    if kind == "kubernetes":
        from tamtree_runner.toolbox.kubernetes import KubernetesSubstrate, in_cluster_client

        if not env.get("TAMTREE_TOOLBOX_TOKEN"):
            # On Docker the agent sits on a network only the app shares; in a
            # cluster, anything that can reach the pod could otherwise run steps.
            raise SystemExit("TAMTREE_TOOLBOX_TOKEN is required on the Kubernetes substrate")
        namespace = env.get("TAMTREE_TOOLBOX_NAMESPACE", "")
        if not namespace:
            raise SystemExit(
                "TAMTREE_TOOLBOX_NAMESPACE is not set (the namespace Toolbox steps run in)"
            )
        return KubernetesSubstrate(
            in_cluster_client(env),
            namespace=namespace,
            proxy_image=proxy_image,
            runtime_class=env.get("TAMTREE_TOOLBOX_RUNTIME_CLASS") or None,
        )
    raise SystemExit(f"TAMTREE_TOOLBOX_SUBSTRATE={kind!r} is not supported")


def main(address: str | None = None, env: Mapping[str, str] | None = None) -> None:
    """`tamtree toolbox-agent`."""
    import uvicorn

    environ = env if env is not None else os.environ
    substrate = build_substrate(environ)
    service = ToolboxAgentService(
        substrate=substrate,
        images=load_images(),
        token=environ.get("TAMTREE_TOOLBOX_TOKEN"),
        max_concurrent=int(environ.get("TAMTREE_TOOLBOX_MAX_CONCURRENT", DEFAULT_MAX_CONCURRENT)),
    )
    host, _, port = (
        address or environ.get("TAMTREE_TOOLBOX_ADDRESS") or "0.0.0.0:50071"
    ).rpartition(":")
    uvicorn.run(
        service.app(reap_on_start=True), host=host or "0.0.0.0", port=int(port), log_level="info"
    )

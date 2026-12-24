"""The Docker substrate: one internal network, one proxy container and one
tool container per step, over the Docker Engine API on a Unix socket.

The agent is the only process given the socket, and this module is the only
code in it that speaks to the daemon. Every container it creates gets the same
floor, written out below rather than assembled from the request: a read-only
root, `/tmp` as a small tmpfs, no capabilities, `no-new-privileges`, the
`nobody` user, memory (without swap), CPU and pid limits, no mounts, no
devices, no host namespaces. The tool's network is the step's own `internal`
network, whose one other member is the proxy; the proxy alone is also on the
egress network.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Any
from urllib.parse import quote

import httpx

from tamtree_runner.toolbox.proxy import CONFIG_ENV, PROXY_PORT, READY_LINE
from tamtree_runner.toolbox.substrate import (
    LABEL,
    LABEL_STEP,
    NONROOT_USER,
    PROXY_MEMORY_MB,
    PROXY_PIDS,
    PROXY_READY_TIMEOUT_S,
    TMPFS_MB,
    StepOutcome,
    StepSpec,
    SubstrateError,
    tail,
)

API_VERSION = "v1.43"
DEFAULT_SOCKET = "/var/run/docker.sock"
_PROXY_ALIAS = "proxy"
_MB = 1024 * 1024


def docker_client(socket_path: str = DEFAULT_SOCKET) -> httpx.AsyncClient:
    transport = httpx.AsyncHTTPTransport(uds=socket_path)
    return httpx.AsyncClient(
        transport=transport, base_url=f"http://docker/{API_VERSION}", timeout=60.0
    )


def floor_host_config(
    *, memory_mb: int, cpus: float, pids: int, network_mode: str
) -> dict[str, Any]:
    """The HostConfig every container gets. Nothing in a request reaches it
    except the limits, which the agent has already capped at the manifest's."""
    return {
        "NetworkMode": network_mode,
        "ReadonlyRootfs": True,
        "Tmpfs": {"/tmp": f"rw,noexec,nosuid,nodev,size={TMPFS_MB}m"},
        "CapDrop": ["ALL"],
        "SecurityOpt": ["no-new-privileges:true"],
        "Privileged": False,
        "IpcMode": "private",
        "Memory": memory_mb * _MB,
        "MemorySwap": memory_mb * _MB,
        "NanoCpus": int(cpus * 1_000_000_000),
        "PidsLimit": pids,
        "LogConfig": {"Type": "json-file", "Config": {"max-size": "20m"}},
    }


def demux(raw: bytes) -> tuple[bytes, bytes]:
    """Split a non-TTY log stream into `(stdout, stderr)`: frames of an
    8-byte header (stream, 0, 0, 0, big-endian size) and the payload."""
    out, err = bytearray(), bytearray()
    i = 0
    while i + 8 <= len(raw):
        stream, size = raw[i], int.from_bytes(raw[i + 4 : i + 8], "big")
        chunk = raw[i + 8 : i + 8 + size]
        (out if stream == 1 else err).extend(chunk)
        i += 8 + size
    return bytes(out), bytes(err)


class DockerSubstrate:
    name = "docker"

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        proxy_image: str,
        egress_network: str,
    ) -> None:
        self._client = client
        self._proxy_image = proxy_image
        self._egress_network = egress_network

    # -- the Engine API, narrowly ------------------------------------------

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise SubstrateError(f"the Docker daemon is not reachable: {error}") from error
        return response

    async def _ok(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        response = await self._call(method, path, **kwargs)
        if response.status_code >= 400:
            raise SubstrateError(
                f"Docker {method} {path.split('?')[0]} failed ({response.status_code}):"
                f" {response.text[:300]}"
            )
        return response

    async def ensure_image(self, image: str) -> None:
        found = await self._call("GET", f"/images/{quote(image, safe='')}/json")
        if found.status_code == 200:
            return
        response = await self._ok(
            "POST", "/images/create", params={"fromImage": image}, timeout=600.0
        )
        for line in response.text.splitlines():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("error"):
                raise SubstrateError(f"could not pull {image}: {message['error']}")

    async def _create(self, name: str, body: dict[str, Any]) -> str:
        response = await self._ok("POST", "/containers/create", params={"name": name}, json=body)
        return str(response.json()["Id"])

    async def _logs(self, container: str, *, limit: int) -> tuple[bytes, bytes, bool]:
        """`(stdout, stderr, exceeded)`; reading stops at `limit` bytes."""
        raw = bytearray()
        exceeded = False
        try:
            async with self._client.stream(
                "GET",
                f"/containers/{container}/logs",
                params={"stdout": "1", "stderr": "1"},
            ) as response:
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > limit + 64 * 1024:
                        exceeded = True
                        break
        except httpx.HTTPError as error:
            raise SubstrateError(f"could not read the tool's output: {error}") from error
        out, err = demux(bytes(raw))
        if len(out) > limit:
            exceeded = True
        return out[:limit], err, exceeded

    async def _remove_container(self, container: str) -> None:
        with contextlib.suppress(httpx.HTTPError):
            await self._client.delete(f"/containers/{container}", params={"force": "1", "v": "1"})

    async def _remove_network(self, network: str) -> None:
        with contextlib.suppress(httpx.HTTPError):
            await self._client.delete(f"/networks/{network}")

    # -- one step -----------------------------------------------------------

    def _labels(self, spec: StepSpec, role: str) -> dict[str, str]:
        return {**spec.labels, LABEL: role, LABEL_STEP: spec.step_key}

    async def _start_proxy(self, spec: StepSpec, network: str) -> str:
        body = {
            "Image": self._proxy_image,
            "Cmd": ["toolbox-proxy"],
            "User": NONROOT_USER,
            "Env": [f"{CONFIG_ENV}={spec.proxy_config}"],
            "Labels": self._labels(spec, "proxy"),
            "HostConfig": floor_host_config(
                memory_mb=PROXY_MEMORY_MB,
                cpus=0.5,
                pids=PROXY_PIDS,
                network_mode=self._egress_network,
            ),
        }
        proxy = await self._create(f"{spec.step_key}-proxy", body)
        await self._ok(
            "POST",
            f"/networks/{network}/connect",
            json={"Container": proxy, "EndpointConfig": {"Aliases": [_PROXY_ALIAS]}},
        )
        await self._ok("POST", f"/containers/{proxy}/start")
        deadline = time.monotonic() + PROXY_READY_TIMEOUT_S
        while time.monotonic() < deadline:
            out, _, _ = await self._logs(proxy, limit=64 * 1024)
            if READY_LINE in out.decode("utf-8", "replace"):
                return proxy
            await asyncio.sleep(0.2)
        raise SubstrateError("the step's egress proxy did not start")

    async def run_step(self, spec: StepSpec) -> StepOutcome:
        created: list[str] = []
        network: str | None = None
        try:
            await self.ensure_image(spec.image)
            proxy: str | None = None
            if spec.network:
                await self._ok(
                    "POST",
                    "/networks/create",
                    json={
                        "Name": spec.step_key,
                        "Internal": True,
                        "CheckDuplicate": True,
                        "Labels": self._labels(spec, "network"),
                    },
                )
                network = spec.step_key
                proxy = await self._start_proxy(spec, network)
                created.append(proxy)
            proxy_url = f"http://{_PROXY_ALIAS}:{PROXY_PORT}"
            env = (
                [
                    f"{k}={proxy_url}"
                    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
                ]
                if spec.network
                else []
            )
            tool = await self._create(
                f"{spec.step_key}-tool",
                {
                    "Image": spec.image,
                    "Cmd": list(spec.argv),
                    "User": NONROOT_USER,
                    "Env": env,
                    "Labels": self._labels(spec, "tool"),
                    "HostConfig": floor_host_config(
                        memory_mb=spec.memory_mb,
                        cpus=spec.cpus,
                        pids=spec.pids,
                        network_mode=network or "none",
                    ),
                },
            )
            created.append(tool)
            await self._ok("POST", f"/containers/{tool}/start")
            timed_out = False
            exit_code: int | None = None
            try:
                waited = await asyncio.wait_for(
                    self._ok("POST", f"/containers/{tool}/wait", timeout=None), spec.timeout_s
                )
                exit_code = int(waited.json().get("StatusCode", -1))
            except TimeoutError:
                timed_out = True
                await self._call("POST", f"/containers/{tool}/kill")
            state = (await self._ok("GET", f"/containers/{tool}/json")).json().get("State", {})
            out, err, exceeded = await self._logs(tool, limit=spec.output_bytes)
            proxy_log = ""
            if proxy is not None:
                proxy_out, _, _ = await self._logs(proxy, limit=2 * _MB)
                proxy_log = proxy_out.decode("utf-8", "replace")
            return StepOutcome(
                exit_code=exit_code,
                stdout=out.decode("utf-8", "replace"),
                stderr_tail=tail(err.decode("utf-8", "replace")),
                timed_out=timed_out,
                output_exceeded=exceeded,
                oom_killed=bool(state.get("OOMKilled")),
                proxy_log=proxy_log,
            )
        finally:
            for container in reversed(created):
                await self._remove_container(container)
            if network is not None:
                await self._remove_network(network)

    # -- housekeeping -------------------------------------------------------

    async def reap(self) -> int:
        filters = json.dumps({"label": [LABEL]})
        removed = 0
        containers = await self._ok(
            "GET", "/containers/json", params={"all": "1", "filters": filters}
        )
        for container in containers.json():
            await self._remove_container(str(container["Id"]))
            removed += 1
        networks = await self._ok("GET", "/networks", params={"filters": filters})
        for network in networks.json():
            await self._remove_network(str(network["Id"]))
            removed += 1
        return removed

    async def health(self) -> dict[str, object]:
        version = (await self._ok("GET", "/version")).json()
        return {"substrate": self.name, "engine": version.get("Version", "")}

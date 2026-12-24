"""The Docker substrate against a fake Engine API (`httpx.MockTransport`):
every container gets the floor, the tool is only on the step's internal
network, and everything is removed whatever happens."""

import json
from typing import Any

import httpx
import pytest
from tamtree_runner.toolbox.docker import DockerSubstrate, demux, floor_host_config
from tamtree_runner.toolbox.proxy import READY_LINE
from tamtree_runner.toolbox.substrate import StepSpec, SubstrateError

IMAGE = "acme/probe@sha256:" + "f" * 64


def _frame(stream: int, data: bytes) -> bytes:
    return bytes([stream, 0, 0, 0]) + len(data).to_bytes(4, "big") + data


_STATIC: dict[str, Any] = {
    "/containers/json": [{"Id": "old-tool"}],
    "/networks": [{"Id": "old-net"}],
    "/version": {"Version": "29.0.0"},
}


class _Engine:
    """Just enough of the Docker Engine API to run one step."""

    def __init__(self, *, exit_code: int = 0, wait_forever: bool = False) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.created: dict[str, dict[str, Any]] = {}
        self.removed: list[str] = []
        self.networks_removed: list[str] = []
        self.exit_code = exit_code
        self.wait_forever = wait_forever
        self.killed: list[str] = []

    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1.43")
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
        if path in _STATIC or (path.startswith("/images/") and path.endswith("/json")):
            return httpx.Response(200, json=_STATIC.get(path, {}))
        if path == "/networks/create":
            return httpx.Response(201, json={"Id": "net"})
        if path == "/containers/create":
            name = request.url.params["name"]
            self.created[name] = body
            return httpx.Response(201, json={"Id": name})
        if path.endswith("/wait"):
            if self.wait_forever:
                import asyncio

                await asyncio.sleep(3600)
            return httpx.Response(200, json={"StatusCode": self.exit_code})
        if path.endswith("/logs"):
            if path.endswith("-proxy/logs"):
                log = (
                    READY_LINE + '\nEGRESS {"host": "example.com", "port": 443, "allowed": true}\n'
                )
                return httpx.Response(200, content=_frame(1, log.encode()))
            return httpx.Response(
                200, content=_frame(1, b'{"url": "https://example.com"}\n') + _frame(2, b"warn\n")
            )
        if path.endswith("/kill"):
            self.killed.append(path)
            return httpx.Response(204)
        if path.startswith("/containers/") and path.endswith("/json"):
            return httpx.Response(200, json={"State": {"OOMKilled": False}})
        if request.method == "DELETE" and path.startswith("/containers/"):
            self.removed.append(path.split("/")[2])
            return httpx.Response(204)
        if request.method == "DELETE" and path.startswith("/networks/"):
            self.networks_removed.append(path.split("/")[2])
            return httpx.Response(204)
        if path.endswith("/start") or path.endswith("/connect"):
            return httpx.Response(204)
        return httpx.Response(404, text=f"unexpected {request.method} {path}")


def _substrate(engine: _Engine) -> DockerSubstrate:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(engine.handler), base_url="http://docker/v1.43"
    )
    return DockerSubstrate(client, proxy_image="tamtree:local", egress_network="tt-egress")


def _spec(**overrides: Any) -> StepSpec:
    base: dict[str, Any] = {
        "step_key": "tt-0011223344556677",
        "image": IMAGE,
        "argv": ["-u", "example.com"],
        "network": True,
        "proxy_config": '{"allowed": []}',
        "timeout_s": 30,
        "memory_mb": 256,
        "cpus": 0.5,
        "pids": 100,
        "output_bytes": 1024 * 1024,
    }
    return StepSpec(**(base | overrides))


FLOOR_KEYS = {
    "NetworkMode",
    "ReadonlyRootfs",
    "Tmpfs",
    "CapDrop",
    "SecurityOpt",
    "Privileged",
    "IpcMode",
    "Memory",
    "MemorySwap",
    "NanoCpus",
    "PidsLimit",
    "LogConfig",
}


def test_the_floor_is_exact() -> None:
    floor = floor_host_config(memory_mb=256, cpus=0.5, pids=100, network_mode="net")
    # No key beyond these: nothing in a request can add a mount, a device or a
    # capability, because there is no key for one.
    assert set(floor) == FLOOR_KEYS
    assert floor["ReadonlyRootfs"] is True
    assert floor["CapDrop"] == ["ALL"]
    assert floor["SecurityOpt"] == ["no-new-privileges:true"]
    assert floor["Privileged"] is False
    assert floor["Memory"] == floor["MemorySwap"] == 256 * 1024 * 1024
    assert floor["NanoCpus"] == 500_000_000
    assert "noexec" in floor["Tmpfs"]["/tmp"]


async def test_a_step_runs_behind_its_proxy_and_is_cleaned_up() -> None:
    engine = _Engine()
    outcome = await _substrate(engine).run_step(_spec())
    assert outcome.exit_code == 0
    assert outcome.stdout == '{"url": "https://example.com"}\n'
    assert outcome.stderr_tail == "warn\n"
    assert "EGRESS" in outcome.proxy_log

    network = next(body for method, path, body in engine.calls if path == "/networks/create")
    assert network["Internal"] is True
    tool = engine.created["tt-0011223344556677-tool"]
    proxy = engine.created["tt-0011223344556677-proxy"]
    assert tool["Image"] == IMAGE
    assert tool["User"] == proxy["User"] == "65534:65534"
    assert set(tool["HostConfig"]) == set(proxy["HostConfig"]) == FLOOR_KEYS
    # The tool's only network is the step's; the proxy's is the egress one,
    # and it joins the step's as `proxy`.
    assert tool["HostConfig"]["NetworkMode"] == "tt-0011223344556677"
    assert proxy["HostConfig"]["NetworkMode"] == "tt-egress"
    assert "HTTPS_PROXY=http://proxy:3128" in tool["Env"]
    assert proxy["Cmd"] == ["toolbox-proxy"]
    connect = next(body for method, path, body in engine.calls if path.endswith("/connect"))
    assert connect["EndpointConfig"]["Aliases"] == ["proxy"]
    # Everything it made is gone.
    assert sorted(engine.removed) == sorted(engine.created)
    assert engine.networks_removed == ["tt-0011223344556677"]


async def test_a_step_without_network_gets_none() -> None:
    engine = _Engine()
    await _substrate(engine).run_step(_spec(network=False, proxy_config=""))
    assert list(engine.created) == ["tt-0011223344556677-tool"]
    assert engine.created["tt-0011223344556677-tool"]["HostConfig"]["NetworkMode"] == "none"
    assert engine.created["tt-0011223344556677-tool"]["Env"] == []
    assert not any(path == "/networks/create" for _, path, _ in engine.calls)


async def test_a_step_past_its_deadline_is_killed_and_cleaned_up() -> None:
    engine = _Engine(wait_forever=True)
    outcome = await _substrate(engine).run_step(_spec(timeout_s=0))  # type: ignore[arg-type]
    assert outcome.timed_out
    assert engine.killed == ["/containers/tt-0011223344556677-tool/kill"]
    assert sorted(engine.removed) == sorted(engine.created)


async def test_a_failure_part_way_still_cleans_up() -> None:
    engine = _Engine()
    original = engine.handler

    async def failing(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("-tool/start"):
            return httpx.Response(500, text="boom")
        return await original(request)

    engine.handler = failing  # type: ignore[method-assign]
    with pytest.raises(SubstrateError, match="boom"):
        await _substrate(engine).run_step(_spec())
    assert sorted(engine.removed) == sorted(engine.created)
    assert engine.networks_removed == ["tt-0011223344556677"]


async def test_output_past_the_cap_is_flagged() -> None:
    engine = _Engine()
    outcome = await _substrate(engine).run_step(_spec(output_bytes=10))
    assert outcome.output_exceeded
    assert len(outcome.stdout) == 10


async def test_reap_removes_labelled_leftovers() -> None:
    engine = _Engine()
    assert await _substrate(engine).reap() == 2
    assert engine.removed == ["old-tool"]
    assert engine.networks_removed == ["old-net"]


def test_demux_splits_the_streams() -> None:
    raw = _frame(1, b"out1") + _frame(2, b"err") + _frame(1, b"out2")
    assert demux(raw) == (b"out1out2", b"err")

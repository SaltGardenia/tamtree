"""The per-step egress proxy, over real sockets on loopback. The resolver
and dialer are injected, so "the internet" is a local origin server and DNS is
a dict; the address checks themselves are `resolve_public_address`'s and are
exercised directly at the end."""

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from tamtree_plugin_sdk.http_client import EgressPolicyError, resolve_public_address
from tamtree_plugin_sdk.toolbox import AllowedHost
from tamtree_runner.toolbox.proxy import EgressProxy, ProxyConfig, parse_egress_lines


async def _origin(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    head = await reader.readuntil(b"\r\n\r\n")
    body = json.dumps({"request": head.decode("latin-1")}).encode()
    writer.write(
        b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
    )
    await writer.drain()
    writer.close()


class _World:
    """DNS as a dict; every resolved name dials the local origin."""

    def __init__(self, origin_port: int) -> None:
        self.origin_port = origin_port
        self.answers: dict[str, str] = {"example.com": "93.184.216.34"}
        self.dialed: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> str:
        address = self.answers.get(host)
        if address is None:
            raise EgressPolicyError(f"could not resolve host {host!r}")
        if address.startswith(("10.", "127.", "169.254.")):
            raise EgressPolicyError(f"egress to {host!r} ({address}) is blocked")
        return address

    async def dial(
        self, address: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        self.dialed.append((address, port))
        return await asyncio.open_connection("127.0.0.1", self.origin_port)


@pytest.fixture
async def world() -> AsyncIterator[_World]:
    server = await asyncio.start_server(_origin, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        yield _World(port)


async def _start(proxy: EgressProxy) -> tuple[asyncio.Server, int]:
    server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def _send(port: int, raw: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(raw)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return data


def _proxy(world: _World, *, rps: float = 0.0) -> EgressProxy:
    config = ProxyConfig(
        allowed=[AllowedHost("example.com", include_subdomains=True)],
        requests_per_s=rps,
        concurrency=4,
    )
    lines: list[str] = []
    proxy = EgressProxy(config, resolve=world.resolve, dial=world.dial, emit=lines.append)
    proxy.lines = lines  # type: ignore[attr-defined]
    return proxy


async def test_plain_http_to_a_target_is_forwarded_in_origin_form(world: _World) -> None:
    proxy = _proxy(world)
    server, port = await _start(proxy)
    async with server:
        data = await _send(
            port,
            b"GET http://example.com/a?b=1 HTTP/1.1\r\nHost: example.com\r\n"
            b"Proxy-Authorization: x\r\nConnection: keep-alive\r\n\r\n",
        )
    assert data.startswith(b"HTTP/1.1 200 OK")
    forwarded = json.loads(data.split(b"\r\n\r\n", 1)[1])["request"]
    assert forwarded.startswith("GET /a?b=1 HTTP/1.1\r\n")
    assert "Proxy-Authorization" not in forwarded
    assert "Connection: close" in forwarded and "keep-alive" not in forwarded
    # Connected to the address it checked, not to a name.
    assert world.dialed == [("93.184.216.34", 80)]
    assert parse_egress_lines("\n".join(proxy.lines))[0].allowed  # type: ignore[attr-defined]


async def test_connect_to_a_target_opens_a_tunnel(world: _World) -> None:
    world.answers["api.example.com"] = "93.184.216.35"
    server, port = await _start(_proxy(world))
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"CONNECT api.example.com:443 HTTP/1.1\r\nHost: api.example.com:443\r\n\r\n")
        await writer.drain()
        assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
        writer.write(b"GET /inside HTTP/1.1\r\nHost: api.example.com\r\n\r\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), 5)
        writer.close()
    assert b"GET /inside" in data
    assert world.dialed == [("93.184.216.35", 443)]


@pytest.mark.parametrize(
    ("raw", "status"),
    [
        (b"CONNECT other.net:443 HTTP/1.1\r\n\r\n", b"403"),
        (b"CONNECT example.com.evil.net:443 HTTP/1.1\r\n\r\n", b"403"),
        (b"CONNECT example.com:22 HTTP/1.1\r\n\r\n", b"403"),
        (b"CONNECT 93.184.216.34:443 HTTP/1.1\r\n\r\n", b"403"),
        (b"CONNECT [::1]:443 HTTP/1.1\r\n\r\n", b"400"),
        (b"GET http://169.254.169.254/latest/meta-data HTTP/1.1\r\n\r\n", b""),
        (b"GET http://other.net/ HTTP/1.1\r\n\r\n", b""),
        (b"GET /relative HTTP/1.1\r\nHost: example.com\r\n\r\n", b"400"),
        (b"GET https://example.com/ HTTP/1.1\r\n\r\n", b"400"),
        (b"NONSENSE\r\n\r\n", b"400"),
    ],
)
async def test_everything_else_is_refused_without_dialing(
    world: _World, raw: bytes, status: bytes
) -> None:
    server, port = await _start(_proxy(world))
    async with server:
        data = await _send(port, raw)
    # A refused plain-HTTP request is closed unanswered, so a scanner cannot
    # mistake a refusal for the host's own response.
    assert (data.split(b" ")[1] if data else b"") == status
    assert world.dialed == []


async def test_a_target_that_resolves_to_a_private_address_is_refused(world: _World) -> None:
    # DNS rebinding: the name is a Target, the answer is not public.
    world.answers["internal.example.com"] = "10.0.0.5"
    world.answers["meta.example.com"] = "169.254.169.254"
    proxy = _proxy(world)
    server, port = await _start(proxy)
    async with server:
        for host in (b"internal.example.com", b"meta.example.com"):
            data = await _send(port, b"CONNECT " + host + b":443 HTTP/1.1\r\n\r\n")
            assert data.startswith(b"HTTP/1.1 403")
    assert world.dialed == []
    refused = parse_egress_lines("\n".join(proxy.lines))  # type: ignore[attr-defined]
    assert [r.allowed for r in refused] == [False, False]
    assert "blocked" in refused[0].reason


async def test_new_connections_are_paced(world: _World) -> None:
    server, port = await _start(_proxy(world, rps=10.0))
    loop = asyncio.get_running_loop()
    async with server:
        started = loop.time()
        await asyncio.gather(
            *(_send(port, b"GET http://example.com/ HTTP/1.1\r\n\r\n") for _ in range(4))
        )
        elapsed = loop.time() - started
    # 4 connections at 10/s: the last waits ~0.3 s.
    assert elapsed >= 0.25


def test_malformed_egress_lines_are_ignored() -> None:
    log = "\n".join(
        [
            "TAMTREE-PROXY-READY",
            'EGRESS {"host": "a.example.com", "port": 443, "allowed": true}',
            "EGRESS not json",
            'EGRESS {"host": "b"}',
            "something else",
        ]
    )
    [record] = parse_egress_lines(log)
    assert (record.host, record.port, record.allowed) == ("a.example.com", 443, True)


def test_config_round_trips_through_the_environment() -> None:
    config = ProxyConfig(
        allowed=[AllowedHost("a.example.com", True, (80, 443, 8443))],
        requests_per_s=2.0,
        concurrency=3,
        deadline_s=90.0,
    )
    assert ProxyConfig.from_env(config.to_env()) == config


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
async def test_the_real_resolver_refuses_loopback(host: str) -> None:
    with pytest.raises(EgressPolicyError, match="blocked"):
        await resolve_public_address(host, 443)

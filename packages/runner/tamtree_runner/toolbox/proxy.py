"""The per-step egress proxy (capability packs B1).

One runs beside every Toolbox step, on the step's own network, and it is that
network's only way out. It speaks just enough HTTP proxy to carry a scanner:
`CONNECT host:port` for TLS, and absolute-form requests (`GET http://host/…`)
for plain HTTP. For each connection it:

1. refuses a host (or port) that no allowed Target covers (`host_allowed`);
2. resolves the host itself and refuses it when any address is private,
   loopback, link-local, carrier-grade NAT or metadata
   (`resolve_public_address`);
3. connects to **the address it checked**, never resolving again, so a DNS
   answer that changes between check and connect cannot get around step 2;
4. paces new connections to the step's requests-per-second and concurrency;
5. prints one `EGRESS {json}` line, which the agent collects as the step's
   egress record.

It never sees TLS plaintext, and does not need to: the rule is about hosts.
Configuration comes from one environment variable, so the container needs no
mounts. It exits at its deadline whatever the tool is doing.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

from tamtree_plugin_sdk.http_client import EgressPolicyError, resolve_public_address
from tamtree_plugin_sdk.toolbox import AllowedHost, EgressRecord, host_allowed

__all__ = ["CONFIG_ENV", "PROXY_PORT", "EgressProxy", "ProxyConfig", "main", "parse_egress_lines"]

CONFIG_ENV = "TAMTREE_TOOLBOX_PROXY_CONFIG"
PROXY_PORT = 3128
READY_LINE = "TAMTREE-PROXY-READY"
_EGRESS_PREFIX = "EGRESS "
_MAX_HEAD = 16 * 1024
_HEAD_TIMEOUT_S = 10.0
_CONNECT_TIMEOUT_S = 10.0
_CHUNK = 64 * 1024

Resolver = Callable[[str, int], Awaitable[str]]
Dialer = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


@dataclass(frozen=True)
class ProxyConfig:
    allowed: list[AllowedHost]
    requests_per_s: float = 10.0
    concurrency: int = 10
    deadline_s: float = 300.0
    block_private: bool = True

    def to_env(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_env(cls, raw: str) -> ProxyConfig:
        data = json.loads(raw)
        return cls(
            allowed=[
                AllowedHost(
                    host=str(h["host"]),
                    include_subdomains=bool(h.get("include_subdomains", False)),
                    ports=tuple(int(p) for p in h.get("ports") or (80, 443)),
                )
                for h in data.get("allowed") or []
            ],
            requests_per_s=float(data.get("requests_per_s", 10.0)),
            concurrency=int(data.get("concurrency", 10)),
            deadline_s=float(data.get("deadline_s", 300.0)),
            # Only ever relaxed by a test harness; the agent always sends True.
            block_private=bool(data.get("block_private", True)),
        )


def parse_egress_lines(log: str) -> list[EgressRecord]:
    """The `EGRESS` lines in a proxy's output, as records. Anything else
    (including a malformed line) is ignored rather than trusted."""
    records: list[EgressRecord] = []
    for line in log.splitlines():
        if not line.startswith(_EGRESS_PREFIX):
            continue
        try:
            data = json.loads(line[len(_EGRESS_PREFIX) :])
            records.append(
                EgressRecord(
                    host=str(data["host"])[:253],
                    port=int(data["port"]),
                    allowed=bool(data["allowed"]),
                    reason=str(data.get("reason") or "")[:200],
                )
            )
        except (ValueError, KeyError, TypeError):
            continue
    return records


@dataclass
class _Pacer:
    """New connections at most `rate` per second, across the step."""

    rate: float
    _next: float = 0.0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def wait(self) -> None:
        if self.rate <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            delay = self._next - now
            self._next = max(now, self._next) + 1.0 / self.rate
        if delay > 0:
            await asyncio.sleep(delay)


class EgressProxy:
    def __init__(
        self,
        config: ProxyConfig,
        *,
        resolve: Resolver | None = None,
        dial: Dialer | None = None,
        emit: Callable[[str], None] | None = None,
    ) -> None:
        self._config = config
        self._resolve = resolve or self._default_resolve
        self._dial = dial or asyncio.open_connection
        self._emit = emit or _print_line
        self._slots = asyncio.Semaphore(max(1, config.concurrency))
        self._pacer = _Pacer(config.requests_per_s)
        self.records: list[EgressRecord] = []

    async def _default_resolve(self, host: str, port: int) -> str:
        return await resolve_public_address(host, port, block_private=self._config.block_private)

    def _record(self, host: str, port: int, allowed: bool, reason: str = "") -> None:
        record = EgressRecord(host=host, port=port, allowed=allowed, reason=reason)
        self.records.append(record)
        self._emit(_EGRESS_PREFIX + json.dumps(asdict(record)))

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._handle(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError):
            pass
        finally:
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT_S)
        except asyncio.LimitOverrunError:
            await _reply(writer, 431, "Request Header Fields Too Large")
            return
        if len(head) > _MAX_HEAD:
            await _reply(writer, 431, "Request Header Fields Too Large")
            return
        request_line, _, rest = head.partition(b"\r\n")
        try:
            method, target, version = request_line.decode("latin-1").split(" ")
        except ValueError:
            await _reply(writer, 400, "Bad Request")
            return
        connect = method.upper() == "CONNECT"
        parsed = _target_of(target, connect=connect)
        if parsed is None:
            await _reply(writer, 400, "Bad Request")
            return
        host, port, path = parsed
        if not host_allowed(host, self._config.allowed, port):
            self._record(host, port, False, "not a verified Target of this step")
            await _refuse(writer, connect=connect)
            return
        try:
            address = await self._resolve(host, port)
        except EgressPolicyError as error:
            self._record(host, port, False, str(error))
            await _refuse(writer, connect=connect)
            return
        await self._pacer.wait()
        async with self._slots:
            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    self._dial(address, port), _CONNECT_TIMEOUT_S
                )
            except (OSError, TimeoutError):
                self._record(host, port, False, "could not connect")
                await _reply(writer, 502, "Bad Gateway")
                return
            self._record(host, port, True)
            try:
                if connect:
                    writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    await writer.drain()
                else:
                    upstream_writer.write(_origin_form(method, path, version, rest))
                    await upstream_writer.drain()
                await _pipe_both(reader, writer, upstream_reader, upstream_writer)
            finally:
                upstream_writer.close()


def _target_of(target: str, *, connect: bool) -> tuple[str, int, str] | None:
    """`(host, port, origin-form path)` of a request target, or `None`."""
    if connect:
        host, sep, port_text = target.rpartition(":")
        if not sep or not port_text.isdigit() or not host or host.startswith("["):
            return None
        return host.lower(), int(port_text), ""
    parts = urlsplit(target)
    if parts.scheme != "http" or not parts.hostname:
        # HTTPS goes through CONNECT; an origin-form request has no host to check.
        return None
    try:
        port = parts.port or 80
    except ValueError:
        return None
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return parts.hostname.lower(), port, path


def _origin_form(method: str, path: str, version: str, rest: bytes) -> bytes:
    """The request as the origin expects it: origin-form target, no proxy
    headers, and one request per connection so a keep-alive cannot carry a
    second request to a host this connection was never checked for."""
    lines = [f"{method} {path} {version}".encode("latin-1")]
    for raw in rest.split(b"\r\n"):
        if not raw:
            continue
        name = raw.split(b":", 1)[0].strip().lower()
        if name.startswith(b"proxy-") or name in (b"connection", b"keep-alive"):
            continue
        lines.append(raw)
    lines.append(b"Connection: close")
    return b"\r\n".join(lines) + b"\r\n\r\n"


async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    try:
        while chunk := await source.read(_CHUNK):
            sink.write(chunk)
            await sink.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        if sink.can_write_eof():
            with contextlib.suppress(OSError, RuntimeError):
                sink.write_eof()


async def _pipe_both(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    upstream_reader: asyncio.StreamReader,
    upstream_writer: asyncio.StreamWriter,
) -> None:
    await asyncio.gather(
        _pipe(client_reader, upstream_writer), _pipe(upstream_reader, client_writer)
    )


async def _refuse(writer: asyncio.StreamWriter, *, connect: bool) -> None:
    """A refused tunnel is a 403, which every client reads as "no tunnel". A
    refused plain-HTTP request gets no response at all: a scanner would report
    the proxy's 403 as the host's own answer, a finding that never happened,
    whereas a closed connection reads as what it is, unreachable."""
    if connect:
        await _reply(writer, 403, "Forbidden")


async def _reply(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    writer.write(
        f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
    )
    await writer.drain()


def _print_line(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


async def serve(config: ProxyConfig, *, host: str = "0.0.0.0", port: int = PROXY_PORT) -> None:
    proxy = EgressProxy(config)
    server = await asyncio.start_server(proxy.handle, host, port, limit=_MAX_HEAD)
    _print_line(READY_LINE)
    async with server:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(server.serve_forever(), config.deadline_s)


def main(env: dict[str, Any] | None = None) -> None:
    """`tamtree toolbox-proxy`: reads its configuration from the environment."""
    raw = (env or os.environ).get(CONFIG_ENV)
    if not raw:
        raise SystemExit(f"{CONFIG_ENV} is not set")
    asyncio.run(serve(ProxyConfig.from_env(raw)))

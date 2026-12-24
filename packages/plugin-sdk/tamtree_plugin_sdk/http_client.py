"""`SafeHttpClient`: the only approved path to user-supplied URLs.

Every node reaches the network through `ctx.http()`, so this client
carries SSRF policy everywhere: scheme allowlist, DNS resolution pinning,
private-range denial, per-hop redirect re-validation, egress allowlists on
resolved hosts, timeout and streamed response-size caps.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import socket
from typing import Any, override
from urllib.parse import urlparse, urlunparse

import httpx

__all__ = [
    "AUTH_REQUEST",
    "AUTH_REQUEST_EXTENSION",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DryRunSendError",
    "EgressPolicyError",
    "PinnedEgressTransport",
    "ResponseTooLargeError",
    "SafeHttpClient",
    "check_egress_host",
    "credential_auth_headers",
    "get_bounded",
    "request_bounded",
]


#: 2.11.0: pass as `extensions=AUTH_REQUEST` on a call that only
#: obtains a credential (an OAuth token exchange, a service-account assertion),
#: so a dry run lets it through: building the request a dry run reports can
#: need a token, and getting one changes nothing outside Tamtree. Never mark a
#: call that sends, writes or charges. A plain `httpx.AsyncClient` passes the
#: key through to its transport and ignores it.
AUTH_REQUEST_EXTENSION = "tamtree.auth_request"
AUTH_REQUEST: dict[str, Any] = {AUTH_REQUEST_EXTENSION: True}

#: Methods a dry run may still call: they read, they do not change anything.
_DRY_RUN_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class DryRunSendError(RuntimeError):
    """A step in a dry run tried to send. The node declares
    `supports_dry_run` but called out instead of building its request and
    skipping the call — a bug in the node, stopped before anything went out."""


#: Built-in type names whose spelling differs from their `auth_kind`, for the
#: legacy callers that pass a literal type name and no `auth_kind`.
_AUTH_KIND_BY_BUILTIN_TYPE = {"basic_auth": "basic"}


def credential_auth_headers(
    type_: str, data: dict[str, str], *, auth_kind: str | None = None
) -> dict[str, str]:
    """The outbound HTTP auth header(s) a credential contributes to a request.
    Empty for a public/unknown credential or an OAuth credential that has not
    completed its flow yet (no access token). Single source of truth for auth
    headers across `test_connection`, the MCP client, connectors, and the
    polling-trigger fetch.

    `auth_kind` comes from the credential's merged spec and is what decides the
    shape of the header; `type_` is only the fallback for callers that pass a
    literal built-in name. A contributed type (`linkedin_api`, `google_api`, a
    future HubSpot) has `auth_kind="oauth2"` with a name of its own, so keying
    on the name alone silently returns `{}` — the credential connects, shows
    Connected, and every call it authenticates goes out bare.
    """
    # The two vocabularies are not identical: `auth_kind` is
    # `api_key | basic | bearer | oauth2` (CredentialFieldSpec) while the
    # built-in *type name* for basic is `basic_auth`. Normalise onto auth_kind.
    kind = auth_kind or _AUTH_KIND_BY_BUILTIN_TYPE.get(type_, type_)
    if kind == "bearer":
        token = data.get("token", "").strip()
        return {"Authorization": f"Bearer {token}"} if token else {}
    if kind == "basic":
        username = data.get("username", "")
        password = data.get("password", "")
        if not (username or password):
            return {}
        raw = f"{username}:{password}".encode()
        return {"Authorization": f"Basic {base64.b64encode(raw).decode()}"}
    if kind == "api_key":
        # Guarded because `auth_kind="api_key"` is broader than the `api_key`
        # type itself — `aws_s3` and `aws_sigv4` share the kind but carry no
        # `api_key` field (they sign elsewhere). Emitting `Authorization: ""`
        # for them would be worse than emitting nothing.
        key = data.get("api_key", "").strip()
        if not key:
            return {}
        header = data.get("header_name") or "Authorization"
        return {header: key}
    if kind == "oauth2":
        token = data.get("access_token", "").strip()
        return {"Authorization": f"Bearer {token}"} if token else {}
    return {}


_DEFAULT_TIMEOUT = 30.0
_DEFAULT_MAX_BYTES = 25 * 1024 * 1024

#: The cap a client carries unless its constructor was told otherwise. Public
#: so a caller raising it for one request can say what it is raising it from.
DEFAULT_MAX_RESPONSE_BYTES = _DEFAULT_MAX_BYTES
_MAX_REDIRECTS = 5
_ALLOWED_SCHEMES = frozenset({"http", "https"})


class EgressPolicyError(ValueError):
    """Raised when a URL fails SSRF or egress-allowlist checks."""


class ResponseTooLargeError(ValueError):
    """Raised when a response exceeds the configured size cap."""


def _host_allowed(host: str, allowlist: list[str]) -> bool:
    if not allowlist:
        return True
    host_lower = host.lower().rstrip(".")
    for entry in allowlist:
        suffix = entry.lower().removeprefix("https://").removeprefix("http://").rstrip("/")
        if host_lower == suffix or host_lower.endswith(f".{suffix}"):
            return True
    return False


def _ip_blocked(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address, *, block_private: bool
) -> bool:
    if not block_private:
        return False
    if addr.is_loopback or addr.is_private or addr.is_link_local:
        return True
    if addr.is_multicast or addr.is_unspecified or addr.is_reserved:
        return True
    if isinstance(addr, ipaddress.IPv4Address) and addr in ipaddress.ip_network("100.64.0.0/10"):
        return True
    return isinstance(addr, ipaddress.IPv6Address) and addr in ipaddress.ip_network("fc00::/7")


async def _resolve_host(host: str, port: int) -> list[tuple[socket.AddressFamily, str]]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        # A host that does not resolve raises `gaierror` (an OSError) here rather
        # than returning an empty list — so this, not the `if not infos` guard
        # below, is the real "unresolvable host" path. Convert it to the module's
        # one egress-failure type so every caller sees `EgressPolicyError`
        # (a ValueError) instead of a raw OSError escaping the fail-soft path.
        raise EgressPolicyError(f"could not resolve host {host!r}") from error
    if not infos:
        raise EgressPolicyError(f"could not resolve host {host!r}")
    return [(info[0], info[4][0]) for info in infos]


def _check_resolved(
    host: str, addresses: list[tuple[socket.AddressFamily, str]], *, block_private: bool
) -> str:
    for _, ip_str in addresses:
        addr = ipaddress.ip_address(ip_str)
        if _ip_blocked(addr, block_private=block_private):
            raise EgressPolicyError(f"egress to {host!r} ({ip_str}) is blocked")
    return addresses[0][1]


async def check_egress_host(
    host: str,
    port: int = 443,
    *,
    block_private: bool = True,
    egress_allowlist: list[str] | None = None,
) -> None:
    """Apply the egress policy to a bare hostname (SSRF guard for
    non-HTTP connectors like S3 and Postgres, which never touch ``ctx.http()``).

    Resolves ``host`` and rejects private/loopback/link-local/metadata ranges
    unless ``block_private`` is False, and enforces ``egress_allowlist`` — the
    same checks ``SafeHttpClient`` runs on a URL, so there is one egress policy.
    Raises ``EgressPolicyError`` when the host is disallowed.
    """
    if not host:
        raise EgressPolicyError("host must not be empty")
    if not _host_allowed(host, list(egress_allowlist or [])):
        raise EgressPolicyError(f"host {host!r} is not on the egress allowlist")
    addresses = await _resolve_host(host, port)
    _check_resolved(host, addresses, block_private=block_private)


async def resolve_public_address(host: str, port: int, *, block_private: bool = True) -> str:
    """Resolve `host` and return the address to connect to, refusing the host
    when **any** of its addresses is private, loopback, link-local or
    metadata (2.17.0). For a caller that dials the socket itself (the Toolbox
    egress proxy): connecting to the returned address, rather than resolving
    again, is what keeps a DNS change between check and connect from getting
    around the check. Raises `EgressPolicyError`."""
    if not host:
        raise EgressPolicyError("host must not be empty")
    addresses = await _resolve_host(host, port)
    return _check_resolved(host, addresses, block_private=block_private)


class PinnedEgressTransport(httpx.AsyncBaseTransport):
    """`SafeHttpClient`'s per-request policy as an httpx transport.

    For clients a library builds and drives itself — the MCP SDK's
    streamable-HTTP client takes an ``httpx.AsyncClient`` and never calls
    ``SafeHttpClient``. Every request (so every redirect hop and every
    reconnect, too) is resolved, checked against the private ranges and the
    allowlist, and dialled at the checked IP, with the real hostname kept for
    the Host header, SNI and certificate verification.
    """

    def __init__(
        self,
        *,
        block_private: bool = True,
        egress_allowlist: list[str] | None = None,
        inner: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._block_private = block_private
        self._allowlist = list(egress_allowlist or [])
        self._inner = inner or httpx.AsyncHTTPTransport()

    @override
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.scheme not in _ALLOWED_SCHEMES:
            raise EgressPolicyError(f"unsupported URL scheme {url.scheme!r}")
        host = url.host
        if not host:
            raise EgressPolicyError("URL must include a host")
        if not _host_allowed(host, self._allowlist):
            raise EgressPolicyError(f"host {host!r} is not on the egress allowlist")
        port = url.port or (443 if url.scheme == "https" else 80)
        addresses = await _resolve_host(host, port)
        pinned_ip = _check_resolved(host, addresses, block_private=self._block_private)
        # The Host header was fixed when the request was built from the real
        # URL, so only the dial target moves.
        request.url = url.copy_with(host=pinned_ip)
        request.extensions = {**request.extensions, "sni_hostname": host}
        return await self._inner.handle_async_request(request)

    @override
    async def aclose(self) -> None:
        await self._inner.aclose()


async def _read_bounded(response: httpx.Response, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            await response.aclose()
            raise ResponseTooLargeError(f"response exceeded max size of {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


class SafeHttpClient:
    """Egress-policy-aware async HTTP client.

    Implements the ``httpx.AsyncClient`` surface used by nodes. Each ``request``
    returns a fully-buffered ``httpx.Response`` (size-capped while streaming).
    """

    def __init__(
        self,
        *,
        block_private: bool = True,
        egress_allowlist: list[str] | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
        max_response_bytes: int = _DEFAULT_MAX_BYTES,
        dry_run: bool = False,
    ) -> None:
        self._block_private = block_private
        # The backstop behind `supports_dry_run`. In a dry run
        # only reads and marked credential calls (`AUTH_REQUEST`) go out.
        self._dry_run = dry_run
        self._allowlist = list(egress_allowlist or [])
        self._timeout = timeout
        self._max_bytes = max_response_bytes
        self._client = httpx.AsyncClient(timeout=timeout, follow_redirects=False)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> SafeHttpClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def request(
        self,
        method: str,
        url: str | httpx.URL,
        *,
        max_response_bytes: int | None = None,
        follow_redirects: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        """One request, with every SSRF control applied to every hop.

        `max_response_bytes` raises or lowers the size cap **for this call
        only** and is the sole thing it changes: the scheme allowlist, the
        egress allowlist, DNS resolution pinning, private-range denial, SNI
        and per-hop redirect re-validation all live in `_pin_request`, which
        this does not touch and which still runs on every redirect. It exists
        because a client is built once per node context with one cap, and a
        node that must fetch one large artifact — a generated video, say — had
        otherwise no way to ask for it short of reaching around this class,
        which is the hole closes. Prefer `get_bounded`, which is typed
        for the `httpx.AsyncClient` a node is handed.

        `follow_redirects=False` returns a 3xx as it arrived. A redirect is
        re-sent with this call's headers and body, so a caller carrying a
        credential that belongs to one origin (a bearer token, a signed body)
        opts out rather than hand it to wherever the far side points.
        """
        if self._dry_run and method.upper() not in _DRY_RUN_SAFE_METHODS:
            marked = (kwargs.get("extensions") or {}).get(AUTH_REQUEST_EXTENSION)
            if not marked:
                raise DryRunSendError(
                    f"this is a dry run, but the step tried to send {method.upper()} "
                    f"{httpx.URL(str(url)).host}. Nothing was sent. The step says it can "
                    "dry-run, so this is a bug in it: report it, or set the step Live."
                )
        limit = self._max_bytes if max_response_bytes is None else max_response_bytes
        current = httpx.URL(str(url))
        for hop in range(_MAX_REDIRECTS + 1):
            pinned = await self._pin_request(method, current, **kwargs)
            stream_response = await self._client.send(pinned, stream=True)
            redirect_codes = (301, 302, 303, 307, 308)
            if (
                not follow_redirects
                or stream_response.status_code not in redirect_codes
                or hop == _MAX_REDIRECTS
            ):
                body = await _read_bounded(stream_response, limit)
                return httpx.Response(
                    status_code=stream_response.status_code,
                    headers=stream_response.headers,
                    content=body,
                    request=pinned,
                )
            location = stream_response.headers.get("location")
            await stream_response.aclose()
            if not location:
                raise EgressPolicyError("redirect response missing Location header")
            current = pinned.url.join(location)
            method = "GET" if stream_response.status_code in (301, 302, 303) else method
        raise EgressPolicyError(f"too many redirects (max {_MAX_REDIRECTS})")

    async def get(self, url: str | httpx.URL, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str | httpx.URL, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    async def put(self, url: str | httpx.URL, **kwargs: Any) -> httpx.Response:
        return await self.request("PUT", url, **kwargs)

    async def patch(self, url: str | httpx.URL, **kwargs: Any) -> httpx.Response:
        return await self.request("PATCH", url, **kwargs)

    async def delete(self, url: str | httpx.URL, **kwargs: Any) -> httpx.Response:
        return await self.request("DELETE", url, **kwargs)

    async def head(self, url: str | httpx.URL, **kwargs: Any) -> httpx.Response:
        return await self.request("HEAD", url, **kwargs)

    async def _pin_request(self, method: str, url: httpx.URL, **kwargs: Any) -> httpx.Request:
        parsed = urlparse(str(url))
        if parsed.scheme not in _ALLOWED_SCHEMES:
            raise EgressPolicyError(f"unsupported URL scheme {parsed.scheme!r}")
        host = parsed.hostname
        if not host:
            raise EgressPolicyError("URL must include a host")
        if not _host_allowed(host, self._allowlist):
            raise EgressPolicyError(f"host {host!r} is not on the egress allowlist")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = await _resolve_host(host, port)
        pinned_ip = _check_resolved(host, addresses, block_private=self._block_private)
        pinned_netloc = f"[{pinned_ip}]:{port}" if ":" in pinned_ip else f"{pinned_ip}:{port}"
        pinned_url = urlunparse(parsed._replace(netloc=pinned_netloc))
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("Host", host)
        # The URL host is now the pinned IP so the TCP dial can't be re-targeted
        # by DNS rebinding, but TLS SNI and cert-hostname verification must still
        # use the real hostname — an IP literal suppresses SNI entirely (RFC 6066)
        # and SNI-strict servers then abort the handshake. `sni_hostname` drives
        # httpcore's `server_hostname`, fixing both without moving the dial off
        # the validated IP.
        extensions = dict(kwargs.pop("extensions", {}) or {})
        extensions.pop(AUTH_REQUEST_EXTENSION, None)  # ours, not httpcore's
        extensions.setdefault("sni_hostname", host)
        return httpx.Request(method, pinned_url, headers=headers, extensions=extensions, **kwargs)


async def get_bounded(
    client: httpx.AsyncClient | SafeHttpClient,
    url: str | httpx.URL,
    *,
    max_bytes: int,
    **kwargs: Any,
) -> httpx.Response:
    """GET one resource under an explicit size cap, streaming as it reads.

    **Why this exists.** `ctx.http()` hands a node a client built once, with
    one `max_response_bytes` for every call it will ever make — and the
    constructor is the only place that value can be set, so a node has no
    override to reach for. That is right for the ordinary case and wrong for
    the one where a step's whole job is to fetch a large artifact that a
    provider will stop serving shortly: a generated video, a rendered export.
    Without a seam the only ways out are to raise the cap for every request a
    node makes, or to reach around `SafeHttpClient` entirely — and the second
    is exactly the hole SSRF policy exists to close, so it is not a way out at all.

    **What it does not relax.** Only the size cap. On a `SafeHttpClient` the
    request goes through the same `request()` path as every other call, so the
    scheme allowlist, egress allowlist, DNS pinning, private-range denial, SNI
    and per-hop redirect re-validation are unchanged and still apply to every
    redirect. `max_bytes` is required and has no default, so no caller raises
    the cap by accident.

    **The bound is enforced while reading, not after.** Both branches stream
    and stop at the limit, so an over-size body is abandoned mid-transfer
    rather than buffered and then rejected — a cap that allocated the response
    before refusing it would be a memory limit that raises memory use. A plain
    `httpx.AsyncClient` (a test fake, a `MockTransport`) takes the second
    branch and gets the same bound, and whatever egress controls it carries,
    which for a fake is none — the controls come from the client the runtime
    handed over, exactly as they do for every other call a node makes.

    Raises `ResponseTooLargeError` when the body exceeds `max_bytes`.
    """
    return await request_bounded(client, "GET", url, max_bytes=max_bytes, **kwargs)


async def request_bounded(
    client: httpx.AsyncClient | SafeHttpClient,
    method: str,
    url: str | httpx.URL,
    *,
    max_bytes: int,
    follow_redirects: bool | None = None,
    **kwargs: Any,
) -> httpx.Response:
    """`get_bounded` for any method: one request under an explicit size cap,
    enforced while reading, through the same egress path as every other call.

    `follow_redirects=False` hands a 3xx back instead of re-sending this call's
    headers and body to the redirect target (see `SafeHttpClient.request`).
    Left as `None`, each client keeps its own default — `SafeHttpClient`
    follows (re-validating every hop), a plain `httpx.AsyncClient` does not.
    Raises `ResponseTooLargeError` when the body exceeds `max_bytes`.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if follow_redirects is not None:
        kwargs["follow_redirects"] = follow_redirects
    if isinstance(client, SafeHttpClient):
        return await client.request(method, url, max_response_bytes=max_bytes, **kwargs)
    async with client.stream(method, str(url), **kwargs) as streamed:
        body = await _read_bounded(streamed, max_bytes)
        return httpx.Response(
            status_code=streamed.status_code,
            headers=streamed.headers,
            content=body,
            request=streamed.request,
        )

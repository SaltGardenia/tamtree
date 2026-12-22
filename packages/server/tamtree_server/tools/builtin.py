"""Runtimes for the first-party built-in tools.

`web_fetch`, `http_request` and `current_datetime`, registered in
`native_runtimes` under the entrypoints `tamtree_ai.tools.builtin` names. What
the model is told about each lives there; this module is only what happens when
one is called.

Every request goes out through `SafeHttpClient` with the deployment's
private-range posture (`egress_block_private_effective`, the same one MCP and
knowledge ingestion use), so the scheme allowlist, DNS pinning, private-range
denial and per-hop redirect checks all apply. Bodies are read under a size cap,
and what reaches the model is cut to a length a context can hold, with
`truncated` saying so.

A refusal or a network failure is a failed `ToolResult` with a sentence the
model can act on, never an exception: a crashed tool call ends the turn, and a
model told "that host is blocked" can try another source.
"""

import contextlib
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.http_client import (
    EgressPolicyError,
    ResponseTooLargeError,
    SafeHttpClient,
    request_bounded,
)
from tamtree_plugin_sdk.search import SearchProvider, SearchProviderError
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolSpec

from tamtree_server.db.tenant import set_tenant

__all__ = [
    "CURRENT_DATETIME",
    "HTTP_REQUEST",
    "WEB_FETCH",
    "WEB_SEARCH",
    "CodeRunAvailability",
    "CurrentDatetimeRuntime",
    "HttpRequestRuntime",
    "SearchSetup",
    "WebFetchRuntime",
    "WebSearchRuntime",
    "code_run_hint",
    "resolve_search_setup",
    "search_setup_hint",
]

WEB_FETCH = "builtin.web_fetch"
HTTP_REQUEST = "builtin.http_request"
CURRENT_DATETIME = "builtin.current_datetime"
WEB_SEARCH = "builtin.web_search"

#: What a fetch may download before it is refused outright.
FETCH_MAX_BYTES = 5 * 1024 * 1024
#: What `http_request` may download; an API response, not a document.
REQUEST_MAX_BYTES = 1024 * 1024
#: What reaches the model. Past this the text is cut and `truncated` is set;
#: the harness offloads a large result to the scratch filesystem anyway.
MAX_TEXT_CHARS = 40_000
#: The longest one `web_fetch` waits, below the 60 s default every tool gets
#: (`ToolLimits.timeout_s`). Members fetch pages in parallel batches and a batch
#: waits for its slowest page, so one unresponsive site held a whole crew stage
#: for a minute at a time (crew-chat-answer-delivery, run `…80ae2b`).
WEB_FETCH_TIMEOUT_S = 15.0

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
_TEXT_MIMES = frozenset(
    {"application/json", "application/xml", "application/javascript", "application/x-ndjson"}
)
# Response headers worth showing the model; the rest (cookies, caching, CDN
# chatter) cost context and say nothing it can use.
_SHOWN_HEADERS = ("content-type", "content-length", "location", "retry-after", "etag")

ClientFactory = Callable[[float], SafeHttpClient]


def _elapsed_ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


def _fail(error: str, start: float) -> ToolResult:
    return ToolResult(ok=False, output=None, error=error, duration_ms=_elapsed_ms(start))


def _cut(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_TEXT_CHARS:
        return text, False
    return text[:MAX_TEXT_CHARS], True


def _mime(response: httpx.Response) -> str:
    return (response.headers.get("content-type") or "").split(";")[0].strip().lower()


def _network_error(url: str, error: Exception) -> str:
    """The sentence a model reads when a request did not complete."""
    if isinstance(error, EgressPolicyError):
        return f"Tamtree blocked the request to {url}: {error}."
    if isinstance(error, ResponseTooLargeError):
        return f"The response from {url} was too large to read ({error})."
    if isinstance(error, httpx.TimeoutException):
        return f"The request to {url} timed out."
    return f"The request to {url} failed: {error}."


class _HttpBuiltin:
    """What `web_fetch` and `http_request` share: one egress-policed client per
    call, built with the call's timeout."""

    def __init__(
        self, *, block_private: bool = True, client_factory: ClientFactory | None = None
    ) -> None:
        self._client_factory = client_factory or (
            lambda timeout: SafeHttpClient(block_private=block_private, timeout=timeout)
        )

    #: A ceiling on the call's timeout for this tool; None keeps `limits.timeout_s`.
    max_timeout_s: float | None = None

    def _client(self, limits: ToolLimits) -> SafeHttpClient:
        timeout = float(limits.timeout_s)
        if self.max_timeout_s is not None:
            timeout = min(timeout, self.max_timeout_s)
        return self._client_factory(timeout)


class WebFetchRuntime(_HttpBuiltin):
    """`web_fetch(url)`: GET a page and return its readable text.

    HTML goes through the same block parser knowledge ingestion uses for a
    website crawl (`tamtree_nodes.knowledge.chunking.parse_blocks`), so scripts and
    styles are dropped the same way and there is one extractor, not two."""

    name = WEB_FETCH
    max_timeout_s = WEB_FETCH_TIMEOUT_S

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        start = time.monotonic()
        url = str(input.get("url") or "").strip()
        if not url:
            return _fail("web_fetch needs a url.", start)
        try:
            async with self._client(limits) as client:
                response = await request_bounded(client, "GET", url, max_bytes=FETCH_MAX_BYTES)
        except Exception as error:  # surfaced to the model, never a crash
            return _fail(_network_error(url, error), start)

        from tamtree_nodes.knowledge.chunking import extract_title, parse_blocks

        mime = _mime(response)
        if mime.startswith("text/") or mime in _TEXT_MIMES or mime.endswith("/pdf") or not mime:
            blocks = parse_blocks(response.content, mime or "text/plain")
            # NUL survives text extraction from some plain-text pages, and
            # Postgres refuses it in text and jsonb, where results are kept.
            text, truncated = _cut("\n\n".join(block.text for block in blocks).replace("\x00", ""))
            title = extract_title(blocks, uri=url).replace("\x00", "")
        else:
            text, truncated, title = "", False, ""
        output: dict[str, Any] = {
            # The address the model asked for, which is the one it can cite;
            # the request's own URL carries the pinned IP.
            "url": url,
            "status": response.status_code,
            "content_type": mime,
            "title": title,
            "text": text,
            "truncated": truncated,
        }
        if not text and mime and not mime.startswith("text/"):
            output["note"] = f"The page is {mime}, which web_fetch cannot read as text."
        return ToolResult(ok=True, output=output, error=None, duration_ms=_elapsed_ms(start))


class HttpRequestRuntime(_HttpBuiltin):
    """`http_request(method, url, headers?, json?, body?)`.

    Side-effecting, so on an untrusted channel it parks on approval unless the
    attachment is `allow_autonomous`, and a retry with the same idempotency
    key returns the first result (`CompositeToolRuntime`). It attaches no
    stored credential. Redirects are returned, not followed: following
    one re-sends this call's headers and body to wherever the far side
    points."""

    name = HTTP_REQUEST

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        start = time.monotonic()
        method = str(input.get("method") or "GET").upper()
        url = str(input.get("url") or "").strip()
        if method not in _METHODS:
            return _fail(
                f"http_request does not send {method}; use one of {sorted(_METHODS)}.", start
            )
        if not url:
            return _fail("http_request needs a url.", start)
        raw_headers = input.get("headers")
        headers = (
            {str(key): str(value) for key, value in raw_headers.items()}
            if isinstance(raw_headers, dict)
            else {}
        )
        kwargs: dict[str, Any] = {"headers": headers}
        if input.get("json") is not None:
            kwargs["json"] = input["json"]
        elif input.get("body") is not None:
            kwargs["content"] = str(input["body"]).encode()
        try:
            async with self._client(limits) as client:
                response = await request_bounded(
                    client,
                    method,
                    url,
                    max_bytes=REQUEST_MAX_BYTES,
                    follow_redirects=False,
                    **kwargs,
                )
        except Exception as error:  # surfaced to the model, never a crash
            return _fail(_network_error(url, error), start)

        body, truncated = _cut(response.content.decode("utf-8", errors="replace"))
        output: dict[str, Any] = {
            "status": response.status_code,
            "headers": {
                name: response.headers[name] for name in _SHOWN_HEADERS if name in response.headers
            },
            "body": body,
            "truncated": truncated,
        }
        if _mime(response) == "application/json" and not truncated:
            with contextlib.suppress(ValueError):  # not JSON after all: `body` stands
                output["json"] = json.loads(body)
        return ToolResult(ok=True, output=output, error=None, duration_ms=_elapsed_ms(start))


class CurrentDatetimeRuntime:
    """`current_datetime(timezone?)`: the time now, in UTC or a named zone."""

    name = CURRENT_DATETIME

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        start = time.monotonic()
        zone_name = str(input.get("timezone") or "UTC").strip() or "UTC"
        try:
            zone = ZoneInfo(zone_name)
        except (ZoneInfoNotFoundError, ValueError):
            return _fail(
                f"{zone_name!r} is not an IANA timezone; try a name like Europe/London.", start
            )
        now = self._clock().astimezone(zone)
        output = {
            "iso": now.isoformat(timespec="seconds"),
            "timezone": zone_name,
            "date": now.date().isoformat(),
            "time": now.strftime("%H:%M:%S"),
            "weekday": now.strftime("%A"),
            "unix": int(now.timestamp()),
        }
        return ToolResult(ok=True, output=output, error=None, duration_ms=_elapsed_ms(start))


# -- web_search ------------------------------------------------------------


class SearchSetup:
    """The provider a workspace's web search uses, and the credential it reads."""

    def __init__(self, provider: SearchProvider, credential_id: str) -> None:
        self.provider = provider
        self.credential_id = credential_id


def search_setup_hint(providers: dict[str, SearchProvider]) -> str:
    """What to tell an author (or a model) when web search is not set up."""
    if not providers:
        return "Web search isn't available on this Tamtree."
    names = " or ".join(sorted(provider.display_name for provider in providers.values()))
    return f"Set up web search: add a {names} API key under Credentials."


async def resolve_search_setup(
    conn: AsyncConnection, workspace_id: str, providers: dict[str, SearchProvider]
) -> SearchSetup | None:
    """The workspace's web search: the newest credential whose type a
    registered provider reads. `conn` must already carry the workspace (RLS).

    There is no separate setting: holding a provider's credential *is* the
    setup, so the Credentials page is the one place it is done. When a
    workspace holds several, the newest wins."""
    by_type = {provider.credential_type: provider for provider in providers.values()}
    if not by_type:
        return None
    row = (
        await conn.execute(
            text(
                "SELECT id::text AS id, type FROM credentials"
                " WHERE workspace_id = :ws AND type = ANY(:types)"
                " ORDER BY created_at DESC LIMIT 1"
            ),
            {"ws": workspace_id, "types": sorted(by_type)},
        )
    ).first()
    return None if row is None else SearchSetup(by_type[str(row.type)], str(row.id))


class WebSearchRuntime(_HttpBuiltin):
    """`web_search(query, k?)` through the workspace's search provider.

    The provider gets the egress-policed client and the decrypted credential
    fields, read fresh on every call, never held on the spec."""

    name = WEB_SEARCH

    def __init__(
        self,
        *,
        engine: AsyncEngine,
        registry: PluginRegistry,
        block_private: bool = True,
        client_factory: ClientFactory | None = None,
    ) -> None:
        super().__init__(block_private=block_private, client_factory=client_factory)
        self._engine = engine
        self._registry = registry

    async def _setup(self, workspace_id: str) -> SearchSetup | None:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            return await resolve_search_setup(conn, workspace_id, self._registry.search_providers())

    async def unavailable(self, workspace_id: str) -> str | None:
        """None when a call could run in this workspace, else why not.

        Crew segment resilience: the harness asks before binding the tool,
        so a workspace without a search key never offers it to a model."""
        if (
            await self._setup(workspace_id) is None
            or self._registry.credential_providers().get("envelope") is None
        ):
            return search_setup_hint(self._registry.search_providers())
        return None

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        start = time.monotonic()
        query = str(input.get("query") or "").strip()
        if not query:
            return _fail("web_search needs a query.", start)
        k = input.get("k")
        k = max(1, min(int(k), 20)) if isinstance(k, int | float) and not isinstance(k, bool) else 5
        setup = await self._setup(workspace_id)
        credentials = self._registry.credential_providers().get("envelope")
        if setup is None or credentials is None:
            return _fail(search_setup_hint(self._registry.search_providers()), start)
        try:
            credential = await credentials.get(workspace_id, setup.credential_id)
            async with self._client(limits) as client:
                results = await setup.provider.search(query, k, credential=credential, http=client)
        except SearchProviderError as error:
            return _fail(f"Web search failed: {error}", start)
        except Exception as error:  # surfaced to the model, never a crash
            return _fail(_network_error(setup.provider.display_name, error), start)
        output = {
            "query": query,
            "provider": setup.provider.name,
            "results": [result.model_dump() for result in results[:k]],
        }
        return ToolResult(ok=True, output=output, error=None, duration_ms=_elapsed_ms(start))


# -- code_run --------------------------------------------------------------

CODE_RUN_OFF = (
    "Running code is switched off for this workspace. An admin can allow it under"
    " Settings: \u201cAgents may run code\u201d."
)
CODE_RUN_NO_RUNTIME = "Needs the code runtime, which this deployment doesn't have yet."


async def code_run_hint(conn: AsyncConnection, workspace_id: str, *, runtime: bool) -> str | None:
    """None when agents in this workspace may switch on `code_run`, else why
    not. `runtime` is `Settings.code_run_available()`, true on every
    deployment: `code_run` is built in and runs in the app's own sandbox."""
    if not runtime:
        return CODE_RUN_NO_RUNTIME
    allowed = (
        await conn.execute(
            text("SELECT agents_may_run_code FROM workspaces WHERE id = :ws"), {"ws": workspace_id}
        )
    ).scalar_one_or_none()
    return None if allowed else CODE_RUN_OFF


class CodeRunAvailability:
    """Crew economy: whether `code_run` can run for a workspace, asked by
    the harness before binding it (`CompositeToolRuntime.unavailable_natives`),
    so an agent is never offered a tool every call of which is refused. The
    engine still checks both again on every call."""

    def __init__(self, *, engine: AsyncEngine, runtime: bool) -> None:
        self._engine = engine
        self._runtime = runtime

    async def __call__(self, workspace_id: str) -> str | None:
        if not self._runtime:
            return CODE_RUN_NO_RUNTIME
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            return await code_run_hint(conn, workspace_id, runtime=True)

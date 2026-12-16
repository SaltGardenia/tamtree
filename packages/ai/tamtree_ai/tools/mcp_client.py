"""MCP client transport + `McpHttpToolRuntime`."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlparse

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError
from tamtree_plugin_sdk.http_client import DEFAULT_MAX_RESPONSE_BYTES, PinnedEgressTransport
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolSpec

__all__ = [
    "McpHttpToolRuntime",
    "assert_https_mcp_url",
    "call_remote_tool",
    "list_remote_tools",
    "tool_snapshot",
]


def assert_https_mcp_url(url: str) -> str:
    """MCP registration requires HTTPS."""
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        raise ValueError("MCP server URL must use https")
    if not parsed.netloc:
        raise ValueError("MCP server URL must include a host")
    return url.strip().rstrip("/")


# The only annotation hints MCP's spec defines.: these are self-reported
# by a possibly-untrusted server and must never be relied on for a security
# decision — they sort and pre-select a human's review, nothing more.
_ANNOTATION_KEYS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


def _normalize_annotations(raw: Any) -> dict[str, bool]:
    """A remote server's `annotations` are arbitrary input: coerce to a plain
    dict of the four known boolean hints, dropping unknown keys and anything
    that isn't actually a bool (including `null`), so nothing malformed ever
    reaches the stored snapshot."""
    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        return {}
    return {key: raw[key] for key in _ANNOTATION_KEYS if isinstance(raw.get(key), bool)}


def tool_snapshot(tool: Any) -> dict[str, Any]:
    schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None) or {}
    return {
        "name": str(getattr(tool, "name", "")),
        "description": str(getattr(tool, "description", "") or ""),
        "inputSchema": schema if isinstance(schema, dict) else {},
        "annotations": _normalize_annotations(getattr(tool, "annotations", None)),
    }


def _describe_mcp_error(error: BaseException) -> str:
    """A short, user-safe description of an MCP transport failure. anyio wraps
    the real cause in a `BaseExceptionGroup` (its `str()` is just "unhandled
    errors in a TaskGroup..."), so this unwraps to the underlying failure and
    reports only its kind, host, or status code -- never request/response
    bodies or headers, which is where the server's auth token lives."""
    if isinstance(error, BaseExceptionGroup):
        leaf = error.exceptions[0] if error.exceptions else error
        return _describe_mcp_error(leaf)
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        reason = error.response.reason_phrase
        if status in (401, 403):
            return f"MCP server rejected the credentials ({status} {reason})"
        return f"MCP server returned {status} {reason}"
    if isinstance(
        error, (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.PoolTimeout, httpx.WriteTimeout)
    ):
        return "timed out connecting to the MCP server"
    if isinstance(error, httpx.ConnectError):
        return "could not connect to the MCP server (connection refused or DNS failure)"
    if isinstance(error, httpx.HTTPError):
        return "network error talking to the MCP server"
    if isinstance(error, McpError):
        return f"MCP server error: {error.error.message}"[:200]
    if isinstance(error, ValueError):
        return str(error)
    return f"{type(error).__name__} talking to the MCP server"


@asynccontextmanager
async def _open_session(
    url: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    headers: dict[str, str] | None = None,
    block_private: bool = True,
) -> AsyncIterator[ClientSession]:
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, read=300.0),
        follow_redirects=False,
        headers=headers or None,
        # An MCP server URL is user-supplied, so every request the session
        # makes gets the SafeHttpClient egress policy — resolved, checked
        # against the private ranges, and dialled at the checked address.
        transport=PinnedEgressTransport(block_private=block_private),
    )
    try:
        async with (
            streamable_http_client(url, http_client=client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session
    finally:
        if owns_client:
            await client.aclose()


async def list_remote_tools(
    url: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    headers: dict[str, str] | None = None,
    block_private: bool = True,
) -> list[dict[str, Any]]:
    endpoint = assert_https_mcp_url(url)
    try:
        async with _open_session(
            endpoint, http_client=http_client, headers=headers, block_private=block_private
        ) as session:
            listed = await session.list_tools()
            return [tool_snapshot(tool) for tool in listed.tools]
    except BaseExceptionGroup as error:
        raise RuntimeError(_describe_mcp_error(error)) from error


async def call_remote_tool(
    url: str,
    tool: str,
    arguments: dict[str, Any],
    *,
    http_client: httpx.AsyncClient | None = None,
    headers: dict[str, str] | None = None,
    block_private: bool = True,
) -> tuple[list[Any], Any, bool]:
    """Call one tool and return `(content blocks, structuredContent, isError)`.

    The raw result for a caller that maps it itself — the `mcp` knowledge
    provider turns it into chunks. Same session, same egress policy, same
    HTTPS rule as `McpHttpToolRuntime`; a transport failure raises
    `RuntimeError` with the described cause.
    """
    endpoint = assert_https_mcp_url(url)
    try:
        async with _open_session(
            endpoint, http_client=http_client, headers=headers, block_private=block_private
        ) as session:
            response = await session.call_tool(tool, arguments)
    except (BaseExceptionGroup, httpx.HTTPError) as error:
        raise RuntimeError(_describe_mcp_error(error)) from error
    structured = getattr(response, "structuredContent", None)
    return list(response.content), structured, bool(response.isError)


# Resolves a server's stored credential into auth headers at call time, given
# the tool and its workspace. Injected by the server/worker wiring so this
# package stays free of DB/credential concerns — and so secrets never live on
# the ToolSpec or in graph state.
AuthResolver = Callable[[ToolSpec, str], Awaitable[dict[str, str]]]


class McpHttpToolRuntime:
    """`ToolRuntime` for `kind='mcp_external'`."""

    name = "mcp_http"

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        auth_resolver: AuthResolver | None = None,
        block_private: bool = True,
    ) -> None:
        self._http_client = http_client
        self._auth_resolver = auth_resolver
        self._block_private = block_private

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
        del idempotency_key, limits, binary_store
        started = time.monotonic()
        endpoint = tool.endpoint
        if not endpoint:
            return _fail("mcp_external tool missing endpoint", started)
        mcp_tool_name = tool.entrypoint or tool.id
        try:
            endpoint = assert_https_mcp_url(endpoint)
        except ValueError as error:
            return _fail(str(error), started)

        headers: dict[str, str] = {}
        if self._auth_resolver is not None:
            try:
                headers = await self._auth_resolver(tool, workspace_id)
            except Exception as error:  # a broken credential shouldn't crash the run
                return _fail(f"could not resolve MCP credentials: {error}", started)

        payload = {key: value for key, value in input.items() if not key.startswith("__")}
        try:
            async with _open_session(
                endpoint,
                http_client=self._http_client,
                headers=headers or None,
                block_private=self._block_private,
            ) as session:
                response = await session.call_tool(str(mcp_tool_name), payload)
        except (BaseExceptionGroup, ValueError, httpx.HTTPError) as error:
            return _fail(_describe_mcp_error(error), started)

        content_blocks: list[str] = []
        total_bytes = 0
        for block in response.content:
            text = getattr(block, "text", None)
            rendered = str(text if text is not None else block)
            # The same cap every HTTP path enforces (`_read_bounded`). A
            # user-registered server chooses this payload, and it flows on into
            # the run output, the database and the model's context.
            total_bytes += len(rendered.encode())
            if total_bytes > DEFAULT_MAX_RESPONSE_BYTES:
                return _fail(
                    f"MCP tool result exceeds {DEFAULT_MAX_RESPONSE_BYTES // (1024 * 1024)} MB",
                    started,
                )
            content_blocks.append(rendered)
        output = {"content": content_blocks, "isError": bool(response.isError)}
        return ToolResult(
            ok=not bool(response.isError),
            output=output,
            error=None if not response.isError else "\n".join(content_blocks),
            duration_ms=int((time.monotonic() - started) * 1000),
        )


def _fail(message: str, started: float) -> ToolResult:
    return ToolResult(
        ok=False,
        output=None,
        error=message,
        duration_ms=int((time.monotonic() - started) * 1000),
    )

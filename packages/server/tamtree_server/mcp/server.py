"""`/v1/mcp` — Tamtree as an MCP server (Streamable HTTP, stateless).

**100% REST.** Every tool (`registry.py`, `tools/`) is one `/v1` request,
sent in-process through the app's full `/v1` stack with the caller's own
`Authorization`. Key authentication, rate limits, the route's `scope()` and
target checks, the handler and its audit are the route's; the mount holds no
grants and reads no table, store or engine of its own. A flow is run with
`flows_run`, through `POST /v1/flows/{id}/run` (the per-flow tools were removed
in MP1).

The mount keeps only what belongs to the transport: it refuses a browser
`Origin` other than this instance's (the DNS-rebinding defence the MCP
transport spec requires), and refuses `admin`-scoped keys, because an MCP key
must name the scopes it needs. Both, and the tool list, come from one
`GET /v1/me` per MCP request, which is not counted against the key's limits
(`key_gate.MCP_INNER`); each tool call is counted once, by its own `/v1`
request, and audited as `surface: "mcp"`.
"""

from __future__ import annotations

import contextvars
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI
from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from tamtree_server.mcp.registry import McpTool, all_tools

__all__ = ["mcp_http_endpoint", "mcp_lifespan"]

#: Path-template names (`{flow_id}`) in a route's `path_format`.
_BODYLESS = frozenset({"GET", "DELETE"})


@dataclass(frozen=True)
class _Session:
    """What one `/v1/mcp` request resolved to (contextvar payload)."""

    app: ASGIApp
    #: The caller's own header, forwarded to every `/v1` request it makes.
    authorization: str
    #: The API-key scopes the key holds now, anywhere (`GET /v1/me`).
    scopes: frozenset[str]


_session_var: contextvars.ContextVar[_Session | None] = contextvars.ContextVar(
    "mcp_session", default=None
)
_server = Server("tamtree")


async def _v1(
    app: ASGIApp,
    authorization: str,
    method: str,
    path: str,
    *,
    mode: Literal["preflight", "call"],
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> httpx.Response:
    """One in-process `/v1` request, through the app's full stack."""
    from tamtree_server.auth.key_gate import MCP_INNER

    token = MCP_INNER.set(mode)
    try:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://mcp.internal") as client:
            return await client.request(
                method,
                path,
                params=query,
                json=body if method not in _BODYLESS else None,
                headers={"Authorization": authorization},
            )
    finally:
        MCP_INNER.reset(token)


def _request_parts(
    tool: McpTool, params: BaseModel | dict[str, Any]
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """The tool's parameters as its route's path, query string and body."""
    method, template = tool.route
    bodyless = method in _BODYLESS
    if isinstance(params, BaseModel):
        values = params.model_dump(mode="json", exclude_none=bodyless, exclude_unset=not bodyless)
    else:
        values = dict(params)
    path = template
    for name in [part[1:-1] for part in template.split("/") if part.startswith("{")]:
        if values.get(name) in (None, ""):
            raise ValueError(f"{name} is required")
        path = path.replace("{" + name + "}", quote(str(values.pop(name)), safe=""))
    if bodyless:
        query = {key: value for key, value in values.items() if value not in (None, "")}
        return path, query or None, None
    return path, None, values


def _tool_definition(tool: McpTool) -> Tool:
    output_schema = (
        tool.output_model.model_json_schema(mode="serialization")
        if tool.output_model is not None
        else None
    )
    return Tool(
        name=tool.name,
        description=tool.description,
        inputSchema=tool.input_model.model_json_schema(),
        outputSchema=output_schema,
        annotations=ToolAnnotations(
            readOnlyHint=tool.read_only,
            destructiveHint=tool.destructive,
            idempotentHint=tool.idempotent,
            openWorldHint=tool.open_world,
        ),
    )


@_server.list_tools()  # type: ignore[no-untyped-call,untyped-decorator]
async def _list_tools() -> list[Tool]:
    """The tools whose scope the key holds somewhere. A key holding one on some
    projects only sees it too: the route's own target check decides each call."""
    session = _session_var.get()
    if session is None:
        return []
    return [
        _tool_definition(tool)
        for tool in sorted(all_tools().values(), key=lambda t: t.name)
        if tool.scope in session.scopes
    ]


def _error_result(code: str, message: str, detail: Any = None) -> CallToolResult:
    payload = {"error": {"code": code, "message": message, "detail": detail}}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, default=str))],
        isError=True,
    )


def _ok_result(result: Any) -> CallToolResult:
    if isinstance(result, BaseModel):
        structured = result.model_dump(mode="json")
    elif isinstance(result, dict):
        structured = result
    else:
        structured = {"result": result}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(structured, default=str))],
        structuredContent=structured,
    )


def _rest_error(response: httpx.Response) -> CallToolResult:
    """A `/v1` failure as an MCP error payload: the route's own code, message
    and detail, so an agent reads what a REST client would."""
    try:
        error = response.json().get("error") or {}
    except ValueError:
        error = {}
    if not isinstance(error, dict) or "code" not in error:
        return _error_result("error", f"/v1 answered {response.status_code}")
    return _error_result(str(error["code"]), str(error.get("message", "")), error.get("detail"))


async def _call_registered(session: _Session, tool: McpTool, arguments: dict[str, Any]) -> Any:
    try:
        args = tool.input_model.model_validate(arguments)
    except ValidationError as error:
        return _error_result(
            "validation_error",
            "invalid arguments",
            [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()],
        )
    try:
        path, query, body = _request_parts(tool, tool.params(args))
    except ValueError as error:
        return _error_result("validation_error", str(error))
    response = await _v1(
        session.app,
        session.authorization,
        tool.route[0],
        path,
        mode="call",
        query=query,
        body=body,
    )
    if response.status_code >= 400:
        return _rest_error(response)
    if response.status_code == 204 or not response.content:
        return _ok_result(tool.output_model() if tool.output_model is not None else {})
    data = response.json()
    if tool.result is not None:
        return _ok_result(tool.result(data))
    if tool.output_model is not None:
        return _ok_result(tool.output_model.model_validate(data))
    return _ok_result(data)


@_server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
async def _call_tool(name: str, arguments: dict[str, Any] | None) -> Any:
    session = _session_var.get()
    if session is None:
        return _error_result("unavailable", "server unavailable")
    tool = all_tools().get(name)
    if tool is None:
        return _error_result("not_found", f"unknown tool {name!r}")
    return await _call_registered(session, tool, arguments or {})


@asynccontextmanager
async def mcp_lifespan(app: FastAPI) -> AsyncIterator[None]:
    manager = StreamableHTTPSessionManager(_server, stateless=True)
    async with manager.run():
        app.state.mcp_manager = manager
        try:
            yield
        finally:
            app.state.mcp_manager = None


async def _send_json(send: Send, *, status: int, body: bytes) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _send_json_error(send: Send, *, status: int, code: str, message: str) -> None:
    body = json.dumps({"error": {"code": code, "message": message}}).encode()
    await _send_json(send, status=status, body=body)


def _bearer_header(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return f"Bearer {value.strip()}"


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def origin_allowed(origin: str | None) -> bool:
    """No `Origin` (a CLI or server-side client) is allowed; a browser
    `Origin` must be this instance's own public origin."""
    if origin is None:
        return True
    from tamtree_server.platform.settings import current_settings

    return origin.strip().lower() == _origin_of(current_settings().public_url)


async def _handle_mcp_http(scope: Scope, receive: Receive, send: Send) -> None:
    request = Request(scope, receive)
    manager = getattr(request.app.state, "mcp_manager", None)
    if manager is None:
        await _send_json_error(
            send, status=503, code="unavailable", message="MCP session manager is not running"
        )
        return
    if getattr(request.app.state, "v1", None) is None:
        await _send_json_error(
            send, status=503, code="unavailable", message="API dependencies are not configured"
        )
        return
    if not origin_allowed(request.headers.get("origin")):
        await _send_json_error(
            send,
            status=403,
            code="forbidden",
            message="this Origin may not call /v1/mcp",
        )
        return
    authorization = _bearer_header(request)
    if authorization is None:
        await _send_json_error(
            send, status=401, code="unauthorized", message="a valid API key is required"
        )
        return
    # The key, through REST: `/v1/me` authenticates it (the `/v1` gate's own
    # 401s) and says what it was minted with and what it holds now.
    me = await _v1(request.app, authorization, "GET", "/v1/me", mode="preflight")
    if me.status_code != 200:
        await _send_json(send, status=me.status_code, body=me.content)
        return
    described = me.json()
    if "admin" in described["key"]["declared_scopes"]:
        await _send_json_error(
            send,
            status=403,
            code="forbidden",
            message=(
                "admin-scoped keys are refused on /v1/mcp: mint a key that names the"
                " scopes it needs (the 'Claude / MCP' preset)"
            ),
        )
        return
    session = _Session(
        app=request.app,
        authorization=authorization,
        scopes=frozenset(held["scope"] for held in described["scopes"]),
    )
    session_token = _session_var.set(session)
    try:
        await manager.handle_request(scope, receive, send)
    finally:
        _session_var.reset(session_token)


class _McpAsgiApp:
    """Raw ASGI app for the `/v1/mcp` mount. Being a callable instance (not a
    function) makes Starlette's `Route` treat it as an ASGI app and hand it the
    untouched `(scope, receive, send)` the `mcp` manager needs."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await _handle_mcp_http(scope, receive, send)


mcp_http_endpoint = _McpAsgiApp()

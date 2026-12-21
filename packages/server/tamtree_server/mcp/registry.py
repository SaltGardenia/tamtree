"""Tamtree MCP, MP2: the tool registry.

A tool is a description of one `/v1` request (rule 1 of the plan, and the
"100% REST" rule of MP2). It names its route and scope, and its function maps
the tool's arguments onto that route's parameters. The mount sends the request
in-process through the app's full `/v1` stack, with the caller's own key: key
authentication, rate limits, the route's `scope()` and target checks, the
handler and its audit are the route's, so the security review of a tool *is*
the review of its REST twin. The MCP layer adds no authority of its own and
reaches nothing but `/v1`; `test_mcp_authoring.py` fails CI if a tool and its
route drift.

A tool function returns its route's parameters by name, usually just its
arguments. Names in the path template fill the path; for `GET` and `DELETE` the
rest are the query string (`None` and `""` left out), otherwise the JSON body
(only the fields the caller set, so a `PATCH` keeps "absent" and "null"
apart). `result`, when given, turns the route's JSON into the tool's output.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

__all__ = ["McpTool", "Params", "all_tools", "core_tools", "mcp_tool"]

#: What a tool function returns: its arguments, or the route's parameters.
Params = BaseModel | dict[str, Any]
ToolParams = Callable[[Any], Params]


@dataclass(frozen=True)
class McpTool:
    name: str
    description: str
    #: The REST twin, `(METHOD, path_format)` as `APIRoute` spells it.
    route: tuple[str, str]
    scope: str
    input_model: type[BaseModel]
    output_model: type[BaseModel] | None
    read_only: bool
    destructive: bool
    idempotent: bool
    #: Reaches beyond Tamtree (a credential test, a git fetch, a run).
    open_world: bool
    params: ToolParams
    #: The route's JSON body to the tool's output, when they differ.
    result: Callable[[Any], Any] | None = None


_REGISTRY: dict[str, McpTool] = {}


def mcp_tool(
    name: str,
    *,
    route: tuple[str, str],
    scope: str,
    input: type[BaseModel],
    output: type[BaseModel] | None = None,
    read_only: bool,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = False,
    result: Callable[[Any], Any] | None = None,
) -> Callable[[ToolParams], ToolParams]:
    def register(fn: ToolParams) -> ToolParams:
        if name in _REGISTRY:
            raise ValueError(f"duplicate MCP tool {name!r}")
        description = " ".join((fn.__doc__ or "").split())
        _REGISTRY[name] = McpTool(
            name=name,
            description=description,
            route=route,
            scope=scope,
            input_model=input,
            output_model=output,
            read_only=read_only,
            destructive=destructive,
            idempotent=idempotent or read_only,
            open_world=open_world,
            params=fn,
            result=result,
        )
        return fn

    return register


def core_tools() -> dict[str, McpTool]:
    """The core's own tools, loading the tool modules on first call."""
    from tamtree_server.mcp import tools  # noqa: F401  (registers on import)

    return _REGISTRY


def _route_params(args: BaseModel) -> Params:
    return args


def all_tools() -> dict[str, McpTool]:
    """The core's tools, then the installed application extension's.

    An extension's tools are descriptors (`ExtensionMcpTool`), checked when
    the app was created against its own `/v1/x/{name}` routes; here they
    become tools like the core's, whose arguments are their route's
    parameters by name. Read per call, so installing or removing the
    extension is reflected at once."""
    from tamtree_server.workspaces.application import extension_mcp_tools

    tools = dict(core_tools())
    for path, described in extension_mcp_tools():
        tools[described.name] = McpTool(
            name=described.name,
            description=" ".join(described.description.split()),
            route=(described.method, path),
            scope=described.scope,
            input_model=described.input,
            output_model=described.output,
            read_only=described.read_only,
            destructive=described.destructive,
            idempotent=described.idempotent or described.read_only,
            open_world=described.open_world,
            params=_route_params,
        )
    return tools

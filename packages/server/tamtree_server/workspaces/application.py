"""The server's side of the application extension (`tamtree_kernel.application`).

One place answers "is an extension installed, and which": `application_extension()`
loads it once per process against this server's facade version and remembers
the answer. The API app, the worker and the CLI all ask here, so they cannot
disagree. Everything is a no-op when none is installed.

A worker imports this module at boot, so it imports nothing the worker's import
budget excludes (`tamtree_server.auth.session`, `tamtree_server.v1.api`): the one route that
needs a session, `GET /api/edition`, lives in `edition_api`.
"""

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from tamtree_kernel.application import (
    ApplicationExtension,
    ApplicationExtensionError,
    ExtensionMcpTool,
    load_application_extension,
    validate_application_extension,
)
from tamtree_kernel.hooks import AuditEntry, AuditSink
from tamtree_kernel.registry import PluginRegistry

from tamtree_server.ext import EXT_VERSION

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine
    from tamtree_engine.runtime import RuntimeContext

__all__ = [
    "EXTENSION_API_PREFIX",
    "EXTENSION_ROUTE_PREFIX",
    "EditionOut",
    "application_extension",
    "attach_to_worker",
    "boot_api_extension",
    "edition",
    "ensure_extension_schedules",
    "extension_api_routers",
    "extension_mcp_tools",
    "extension_routers",
    "override_application_extension",
]

logger = logging.getLogger(__name__)

#: Every extension route lives under here, outside the studio role matrix.
EXTENSION_ROUTE_PREFIX = "/api/x"
#: Every extension API route (API keys, not a session) lives under here.
EXTENSION_API_PREFIX = "/v1/x"
COMMUNITY_EDITION = "community"

_UNSET: Any = object()
_cached: Any = _UNSET


def application_extension() -> ApplicationExtension | None:
    """The installed extension, loaded once per process. Raises
    `ApplicationExtensionError` if one is installed and cannot be used."""
    global _cached
    if _cached is _UNSET:
        _cached = load_application_extension(host_version=EXT_VERSION)
    extension: ApplicationExtension | None = _cached
    return extension


def override_application_extension(extension: object | None) -> Callable[[], None]:
    """Install `extension` as this process's answer without an entry point, or
    `None` for "none installed". Returns the function that restores what was
    there. For tests; `tamtree_testkit` wraps it in a fixture."""
    global _cached
    previous = _cached
    _cached = (
        None
        if extension is None
        else validate_application_extension(extension, host_version=EXT_VERSION)
    )
    try:
        _swap_authorization(_cached)
    except Exception:
        _cached = previous
        _swap_authorization(None if previous is _UNSET else previous)
        raise

    def restore() -> None:
        global _cached
        _cached = previous
        _swap_authorization(None if previous is _UNSET else previous)

    return restore


def _swap_authorization(extension: ApplicationExtension | None) -> None:
    # The catalogue is closed by the first `create_app` in a test process, so
    # an extension installed afterwards swaps its rows in past the freeze.
    from tamtree_server.auth.authz import _swap_extension_authorization

    if extension is None:
        _swap_extension_authorization(None, None)
    else:
        _swap_extension_authorization(extension.name, extension.authorization())


def install_extension_authorization() -> None:
    """Add the installed extension's permissions, route rows and path
    parameters to the core's authorization. `create_app` calls it before the
    catalogue closes; once they are in, a second call is a no-op."""
    from tamtree_server.auth.authz import install_extension_authorization as install
    from tamtree_server.auth.authz import installed_extension_name

    extension = application_extension()
    if extension is None or installed_extension_name() == extension.name:
        return
    install(extension.name, extension.authorization())


# -- the edition ------------------------------------------------------------------


class EditionOut(BaseModel):
    edition: str
    features: list[str]
    ext_version: str


def edition() -> EditionOut:
    """Which edition this instance runs and which features it turned on. With
    no extension: the community edition and no features."""
    extension = application_extension()
    if extension is None:
        return EditionOut(edition=COMMUNITY_EDITION, features=[], ext_version=EXT_VERSION)
    return EditionOut(
        edition=extension.edition,
        features=sorted(set(extension.features())),
        ext_version=EXT_VERSION,
    )


# -- API boot -------------------------------------------------------------------


def extension_routers(
    gate: Callable[..., Awaitable[object]],
) -> list[tuple[APIRouter, str, list[Any]]]:
    """`(router, prefix, dependencies)` for each router the extension
    contributes, mounted under `/api/x/{name}` behind `gate`."""
    extension = application_extension()
    if extension is None:
        return []
    prefix = f"{EXTENSION_ROUTE_PREFIX}/{extension.name}"
    return [(router, prefix, [Depends(gate)]) for router in extension.routers()]


def extension_api_routers() -> list[tuple[APIRouter, str]]:
    """`(router, prefix)` for each API router the extension contributes,
    mounted under `/v1/x/{name}`. There the `/v1` key gate applies as on a
    core `/v1` route: key authentication, rate limits, audit attribution and
    the route's one scope declaration. Raises `ApplicationExtensionError` for
    a route that does not declare exactly one scope, or declares a scope no
    one registered, so a route is never mounted open."""
    extension = application_extension()
    if extension is None:
        return []
    # Not on the `ApplicationExtension` protocol: an extension built before
    # facade 1.5 does not have it and still validates.
    api_routers = getattr(extension, "api_routers", None)
    routers: list[APIRouter] = list(api_routers()) if api_routers is not None else []
    prefix = f"{EXTENSION_API_PREFIX}/{extension.name}"
    for router in routers:
        for route in router.routes:
            _check_api_route(extension.name, route)
    return [(router, prefix) for router in routers]


def extension_mcp_tools() -> list[tuple[str, ExtensionMcpTool]]:
    """`(full_path, tool)` for each MCP tool the extension describes,
    the path under `/v1/x/{name}`. Raises `ApplicationExtensionError` for a
    tool whose name does not start with the extension's, repeats another, or
    does not match one of its API routes with the same scope: a tool can
    never reach past the route it names."""
    from fastapi.routing import APIRoute
    from pydantic import BaseModel

    from tamtree_server.mcp.registry import core_tools

    extension = application_extension()
    if extension is None:
        return []
    mcp_tools = getattr(extension, "mcp_tools", None)  # facade 1.6, optional
    tools = list(mcp_tools()) if mcp_tools is not None else []
    if not tools:
        return []
    declared: dict[tuple[str, str], str | None] = {}
    for router, _ in extension_api_routers():
        for route in router.routes:
            if isinstance(route, APIRoute):
                scopes = [
                    required
                    for dep in route.dependencies
                    if (required := getattr(dep.dependency, "required_scope", None)) is not None
                ]
                for method in route.methods or ():
                    declared[(method, route.path_format)] = scopes[0] if scopes else None
    prefix = f"{extension.name.replace('-', '_')}_"
    base = f"{EXTENSION_API_PREFIX}/{extension.name}"
    seen: set[str] = set()
    out: list[tuple[str, ExtensionMcpTool]] = []
    for tool in tools:
        where = f"extension {extension.name!r} MCP tool {tool.name!r}"
        if not re.fullmatch(rf"{re.escape(prefix)}[a-z0-9_]{{1,56}}", tool.name):
            raise ApplicationExtensionError(f"{where}: its name must start with {prefix!r}")
        if tool.name in seen or tool.name in core_tools():
            raise ApplicationExtensionError(f"{where} repeats another tool's name")
        seen.add(tool.name)
        if not (isinstance(tool.input, type) and issubclass(tool.input, BaseModel)):
            raise ApplicationExtensionError(f"{where}: input must be a pydantic model")
        if tool.output is not None and not (
            isinstance(tool.output, type) and issubclass(tool.output, BaseModel)
        ):
            raise ApplicationExtensionError(f"{where}: output must be a pydantic model")
        key = (tool.method, tool.path)
        if key not in declared:
            raise ApplicationExtensionError(
                f"{where} names {tool.method} {tool.path}, which is not one of its API routes"
            )
        if declared[key] != tool.scope:
            raise ApplicationExtensionError(
                f"{where} declares {tool.scope!r}; its route declares {declared[key]!r}"
            )
        out.append((f"{base}{tool.path}", tool))
    return out


def _check_api_route(name: str, route: object) -> None:
    from fastapi.routing import APIRoute

    from tamtree_server.auth.permissions import api_scopes

    if not isinstance(route, APIRoute):
        raise ApplicationExtensionError(
            f"extension {name!r}: API router holds {route!r}, which is not an HTTP route"
        )
    declared = [
        required
        for dep in route.dependencies
        if (required := getattr(dep.dependency, "required_scope", None)) is not None
    ]
    where = f"extension {name!r} API route {sorted(route.methods or ())} {route.path}"
    if len(declared) != 1:
        raise ApplicationExtensionError(
            f"{where} declares {declared}; an API route declares exactly one scope "
            "(tamtree_server.ext.api.scope)"
        )
    if declared[0] not in api_scopes():
        raise ApplicationExtensionError(
            f"{where} declares {declared[0]!r}, which is not an API-key scope; register it "
            "with v1_scope=True in authorization()"
        )


async def boot_api_extension(
    registry: PluginRegistry, engine: "AsyncEngine", settings: object, audit_sink: AuditSink
) -> None:
    """Hand the extension the registry after the server registered its own
    hooks, and record that it loaded where the plugin inventory is recorded."""
    extension = application_extension()
    if extension is None:
        return
    await extension.on_api_boot(registry, engine, settings)
    await _record_boot(audit_sink, extension, component="api")


async def ensure_extension_schedules(client: object) -> None:
    extension = application_extension()
    if extension is None:
        return
    try:
        await extension.ensure_schedules(client)
    except Exception as exc:  # a schedule is retried at the next boot, like the core's
        logger.warning("application extension %s: schedules not ensured: %s", extension.name, exc)


# -- worker boot ----------------------------------------------------------------


async def attach_to_worker(
    context: "RuntimeContext", engine: "AsyncEngine", settings: object
) -> "RuntimeContext":
    """Boot the extension in a worker process and return the context carrying
    its workflows and activities. The engine imports nothing from here: it only
    sees two more tuples on the context it already takes."""
    extension = application_extension()
    if extension is None:
        return context
    await extension.on_worker_boot(context.registry, engine, settings)
    namespace = context.settings.namespace
    await _record_boot(context.registry.audit_sink(), extension, component="worker")
    return replace(
        context,
        extra_workflows=tuple(extension.workflows(namespace)),
        extra_activities=tuple(extension.activities(namespace)),
    )


async def _record_boot(sink: AuditSink, extension: ApplicationExtension, *, component: str) -> None:
    logger.info(
        "application extension %s loaded (edition=%s, component=%s)",
        extension.name,
        extension.edition,
        component,
    )
    try:
        await sink.record(
            AuditEntry(
                action="application_extension.loaded",
                resource_type="application_extension",
                resource_id=extension.name,
                detail={
                    "component": component,
                    "edition": extension.edition,
                    "features": sorted(set(extension.features())),
                    "supports_ext_version": extension.ext_version,
                    "ext_version": EXT_VERSION,
                },
            )
        )
    except Exception as exc:  # the record is evidence, not a precondition of serving
        logger.warning("application extension %s: boot record failed: %s", extension.name, exc)

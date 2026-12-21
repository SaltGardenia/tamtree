"""Community node plugins — list boot inventory and toggle enablement."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["plugins_router"]

plugins_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])


class PluginOut(BaseModel):
    name: str
    version: str
    kinds: list[str]
    enabled: bool
    node_count: int
    updated_at: datetime | None = None
    #: `failed` for a plugin quarantined at boot — it crashed while
    #: loading, so none of what it provides is available. `error` says why.
    status: Literal["loaded", "failed"] = "loaded"
    error: str | None = None


class PluginPage(BaseModel):
    items: list[PluginOut]


class PluginPatch(BaseModel):
    enabled: bool = Field(description="Whether nodes from this plugin appear in the editor.")


@plugins_router.get("/plugins")
async def list_plugins(ctx: WorkspaceDep, deps: DepsDep) -> PluginPage:
    registry = deps.registry

    node_plugins = registry.node_plugins()
    nodes_by_plugin: dict[str, int] = {}
    for plugin_name in node_plugins.values():
        nodes_by_plugin[plugin_name] = nodes_by_plugin.get(plugin_name, 0) + 1

    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            (
                await conn.execute(
                    text(
                        "SELECT plugin_name, enabled, updated_at FROM workspace_plugins"
                        " WHERE workspace_id = :workspace_id"
                    ),
                    {"workspace_id": ctx.workspace_id},
                )
            )
            .mappings()
            .all()
        )
    overrides = {str(row["plugin_name"]): row for row in rows}

    items: list[PluginOut] = []
    for name, loaded in sorted(registry.plugins().items()):
        override = overrides.get(name)
        enabled = bool(override["enabled"]) if override is not None else True
        items.append(
            PluginOut(
                name=name,
                version=loaded.manifest.version,
                kinds=list(loaded.manifest.kinds),
                enabled=enabled,
                node_count=nodes_by_plugin.get(name, 0),
                updated_at=override["updated_at"] if override is not None else None,
            )
        )
    # Quarantined plugins are listed too: an operator looking for a missing
    # store must see that its plugin failed, not that it was never there.
    for failed in registry.failed().values():
        items.append(
            PluginOut(
                name=failed.name,
                version=failed.version,
                kinds=list(failed.kinds),
                enabled=False,
                node_count=0,
                status="failed",
                error=f"{failed.error} (trace {failed.traceback_digest})",
            )
        )
    return PluginPage(items=items)


@plugins_router.patch("/plugins/{plugin_name}")
async def patch_plugin(
    plugin_name: str, body: PluginPatch, ctx: WorkspaceDep, deps: DepsDep
) -> PluginOut:
    registry = deps.registry
    if plugin_name not in registry.plugins():
        raise ApiError(404, "not_found", f"plugin {plugin_name!r} not found")

    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO workspace_plugins (workspace_id, plugin_name, enabled, updated_at)"
                " VALUES (:workspace_id, :plugin_name, :enabled, now())"
                " ON CONFLICT (workspace_id, plugin_name)"
                " DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = now()"
            ),
            {
                "workspace_id": ctx.workspace_id,
                "plugin_name": plugin_name,
                "enabled": body.enabled,
            },
        )
        row = (
            await conn.execute(
                text(
                    "SELECT enabled, updated_at FROM workspace_plugins"
                    " WHERE workspace_id = :workspace_id AND plugin_name = :plugin_name"
                ),
                {"workspace_id": ctx.workspace_id, "plugin_name": plugin_name},
            )
        ).one()

    loaded = registry.plugins()[plugin_name]
    node_count = sum(1 for plugin in registry.node_plugins().values() if plugin == plugin_name)
    return PluginOut(
        name=plugin_name,
        version=loaded.manifest.version,
        kinds=list(loaded.manifest.kinds),
        enabled=bool(row.enabled),
        node_count=node_count,
        updated_at=row.updated_at,
    )


async def disabled_plugins(deps: V1Deps, workspace_id: str) -> set[str]:
    """Plugins explicitly disabled for this workspace."""
    async with _tx(deps, workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT plugin_name FROM workspace_plugins"
                    " WHERE workspace_id = :workspace_id AND enabled = false"
                ),
                {"workspace_id": workspace_id},
            )
        ).all()
    return {str(row.plugin_name) for row in rows}

"""The declared plugin set and the rollout convergence view.

Three routes that turn "install a plugin on self-host" from an operator ceremony
(edit a file, rebuild, redeploy, hope) into declare → reconcile → verify:

- `GET  /api/admin/plugin-set`         — the current desired state + recent history
- `POST /api/admin/plugin-set`         — append a revision
- `GET  /api/admin/plugin-set/rollout` — which components are running it yet

**Writing a revision cannot cause code execution**, and that is what makes
this API safe to expose at all. A revision is a list of pinned requirement lines
in a table. Code enters the deployment only when an operator builds a new image
from those lines (`tamtree plugins export-requirements`) — outside the
running service, at the moment it has always happened. Nothing here loads,
imports, downloads or installs anything.

**Self-host only.** The whole surface refuses under the hosted multi-tenant
profile: on shared Cloud a tenant's plugin choice would execute in shared
workers, which the cloud corollary forbids outright. The Cloud lane for
extensions is the declarative tier (batches 2-4). The one Cloud beneficiary
of this is Tamtree itself, rolling a verified plugin into its own image.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.settings import Settings
from tamtree_server.plugins.boot import parse_allowlist
from tamtree_server.plugins.plugin_set import (
    EMPTY_SET_HASH,
    PluginSetError,
    normalize_requirements,
    plugin_set_hash,
    refuse_unallowed_distributions,
)
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["plugin_set_router"]

plugin_set_router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_workspace)])

#: How many past revisions the GET returns alongside the current one. The
#: history is the change record, but the endpoint is a control surface, not an
#: archive — an operator wanting the full trail reads the table.
_HISTORY_LIMIT = 20


@asynccontextmanager
async def _instance_tx(deps: V1Deps) -> AsyncIterator[AsyncConnection]:
    """A plain transaction with **no** `app.workspace_id` set, unlike every other
    studio router's: these tables are instance-scoped and carry no RLS policy to
    satisfy (migration 0055). Setting a workspace here would suggest the desired
    state belongs to one."""
    async with deps.db.begin() as conn:
        yield conn


async def _require_instance_operator(
    conn: AsyncConnection, ctx: WorkspaceContext, settings: Settings
) -> None:
    """`declare:plugins` is an owner permission, but a
    declared set is instance-wide, and on an instance with open sign-up any
    stranger owns a workspace. So the owner must also be an instance operator:
    acting in the instance's first workspace (the one the first-run account
    made), or named in `TAMTREE_INSTANCE_OPERATORS`."""
    first = (
        await conn.execute(text("SELECT id FROM workspaces ORDER BY created_at, id LIMIT 1"))
    ).scalar_one_or_none()
    if first is not None and str(first) == ctx.workspace_id:
        return
    operators = settings.instance_operator_emails()
    user_id = ctx.principal.removeprefix("user:") if ctx.principal.startswith("user:") else None
    if operators and user_id is not None:
        email = (
            await conn.execute(text("SELECT email FROM users WHERE id = :id"), {"id": user_id})
        ).scalar_one_or_none()
        if email is not None and str(email).lower() in operators:
            return
    raise ApiError(
        403,
        "forbidden",
        "Only an instance operator can declare the plugin set: an owner of the first"
        " workspace, or an address in TAMTREE_INSTANCE_OPERATORS.",
    )


def _refuse_on_hosted() -> None:
    if Settings().is_hosted_profile():
        raise ApiError(
            403,
            "not_available",
            "The plugin set is a self-host operator surface. On the hosted "
            "multi-tenant profile, code plugins are Tamtree's own image contents "
            "and the tenant extension path is the declarative tier.",
        )


class PluginSetRevisionOut(BaseModel):
    revision: int = Field(description="The revision's id; higher is newer.")
    requirements: list[str]
    set_hash: str
    note: str
    created_by: str
    created_at: datetime


class PluginSetOut(BaseModel):
    # None on an instance that has never declared one. The *hash* is still
    # present (the empty set's), because "no third-party plugins declared" is a
    # desired state like any other and a converged stock deployment must not
    # read as unknown.
    current: PluginSetRevisionOut | None
    set_hash: str
    history: list[PluginSetRevisionOut]


class PluginSetIn(BaseModel):
    requirements: list[str] = Field(
        description=(
            "Pinned pip requirement lines naming third-party plugin distributions, "
            "e.g. ['acme-tamtree-confluence==1.2.0']. Empty declares no third-party "
            "plugins. Normalized and sorted before storage."
        )
    )
    note: str = Field(default="", description="One line on why, for the history.")


class ComponentStateOut(BaseModel):
    component: str
    booted_at: datetime | None
    set_hash: str | None
    requirements: list[str]
    converged: bool


class RolloutOut(BaseModel):
    desired: PluginSetRevisionOut | None
    desired_set_hash: str
    components: list[ComponentStateOut]
    converged: bool


def _revision_out(row: RowMapping) -> PluginSetRevisionOut:
    return PluginSetRevisionOut(
        revision=int(row["id"]),
        requirements=list(row["requirements"]),
        set_hash=str(row["set_hash"]),
        note=str(row["note"]),
        created_by=str(row["created_by"]),
        created_at=row["created_at"],
    )


_SELECT_HISTORY = text(
    "SELECT id, requirements, set_hash, note, created_by, created_at"
    " FROM plugin_set_revisions ORDER BY id DESC LIMIT :limit"
)


@plugin_set_router.get("/plugin-set")
async def get_plugin_set(ctx: WorkspaceDep, deps: DepsDep) -> PluginSetOut:
    _refuse_on_hosted()
    async with _instance_tx(deps) as conn:
        rows = (await conn.execute(_SELECT_HISTORY, {"limit": _HISTORY_LIMIT})).mappings().all()
    revisions = [_revision_out(row) for row in rows]
    current = revisions[0] if revisions else None
    return PluginSetOut(
        current=current,
        set_hash=current.set_hash if current is not None else EMPTY_SET_HASH,
        history=revisions[1:],
    )


@plugin_set_router.post("/plugin-set")
async def append_plugin_set(
    body: PluginSetIn, ctx: WorkspaceDep, deps: DepsDep
) -> PluginSetRevisionOut:
    """Append a revision. Declaring is not installing — see the module docstring.

    Owner-only, in `ROUTE_TABLE` — the rule is blanket, so it belongs in
    the matrix rather than in here where a reviewer would have to go looking."""
    _refuse_on_hosted()
    settings = Settings()
    try:
        requirements = normalize_requirements(body.requirements)
        refuse_unallowed_distributions(
            requirements, allowed=parse_allowlist(settings.plugins_allowed)
        )
    except PluginSetError as exc:
        raise ApiError(422, "invalid_plugin_set", str(exc)) from exc

    set_hash = plugin_set_hash(requirements)
    async with _instance_tx(deps) as conn:
        await _require_instance_operator(conn, ctx, settings)
        row = (
            await conn.execute(
                text(
                    "INSERT INTO plugin_set_revisions (requirements, set_hash, note, created_by)"
                    " VALUES (CAST(:requirements AS jsonb), :set_hash, :note, :created_by)"
                    " RETURNING id, requirements, set_hash, note, created_by, created_at"
                ),
                {
                    "requirements": json.dumps(requirements),
                    "set_hash": set_hash,
                    "note": body.note,
                    "created_by": ctx.principal or "unknown",
                },
            )
        ).mappings()
        revision = _revision_out(row.one())
        # The config mutation is recorded in the acting workspace's
        # trail, where the operator who made it can actually read it. The
        # instance-level record is `plugin_set_revisions` itself — append-only by
        # grant, and it is the desired state rather than a copy of it.
        #
        # `audit_log` is the one RLS-protected table this handler touches, so the
        # workspace is set here rather than in `_tx`: it scopes the audit row and
        # nothing else, which is exactly the claim being made.
        await set_tenant(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="plugin_set.declare",
            target_type="instance",
            target_id=str(revision.revision),
            metadata={
                "set_hash": set_hash,
                "note": body.note,
                "requirements": requirements,
            },
        )
    return revision


@plugin_set_router.get("/plugin-set/rollout")
async def get_plugin_set_rollout(ctx: WorkspaceDep, deps: DepsDep) -> RolloutOut:
    """Which components are running the declared set yet.

    Report-only, always. A component whose hash differs is not refusing to
    serve and must not be made to: the old image can never match a set declared
    after it booted, and refusing would deadlock the very rollout that fixes it.
    """
    _refuse_on_hosted()
    async with _instance_tx(deps) as conn:
        revision_rows = (await conn.execute(_SELECT_HISTORY, {"limit": 1})).mappings().all()
        component_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT component, set_hash, requirements, booted_at"
                        " FROM plugin_set_boot_reports ORDER BY component"
                    )
                )
            )
            .mappings()
            .all()
        )

    desired = _revision_out(revision_rows[0]) if revision_rows else None
    desired_hash = desired.set_hash if desired is not None else EMPTY_SET_HASH
    components = [
        ComponentStateOut(
            component=str(row["component"]),
            booted_at=row["booted_at"],
            set_hash=str(row["set_hash"]),
            requirements=list(row["requirements"]),
            converged=str(row["set_hash"]) == desired_hash,
        )
        for row in component_rows
    ]
    # An instance with no reports at all is **not** converged: nothing has
    # confirmed anything. Reporting `true` there would make the flag mean
    # "no evidence of divergence", which is what an operator would trust it not
    # to mean.
    converged = bool(components) and all(component.converged for component in components)
    return RolloutOut(
        desired=desired,
        desired_set_hash=desired_hash,
        components=components,
        converged=converged,
    )

"""Managed templates: newer gallery versions of a flow the workspace installed.

A flow a gallery install wrote is the workspace's copy. When the gallery that
ships with this instance has another version of its package, the copy offers
it:

- **Take update**: the package is re-imported in `promote` mode onto this
  flow. The flow keeps its id; the new draft is recorded in draft history; the
  other resources the last gallery install of the package wrote are updated in
  place (`template_collisions.prior_install_resources`). The published
  version keeps running until someone publishes.
- **Keep mine**: that version is dismissed.
- **Install as copy**: an ordinary install beside it.

A copy is *edited* when its draft no longer hashes to the base the install
wrote (`templates/bases.py`). `POST /api/templates/updates/apply` takes the
update for every install whose flows are all unedited, and publishes them when
the install has `auto_update`, through `studio.publish_flow` as the caller, so
gates, evals and approvals apply. Pull, not push: nothing applies an update
until someone asks.

An update that can reach endpoints or credentials needs consent again
(`acknowledged_grants`), as an import does; "apply all" leaves those for a
person to review.
"""

from __future__ import annotations

import json
import uuid
from functools import lru_cache
from typing import Any, Literal, Protocol

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.auth.authz import AuthzDep
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import V1Deps, base_deps
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.templates.bases import HASH_SQL, step_changes


class FlowPublisher(Protocol):
    """`studio.publish_flow`. The composition root (`app.py`) puts it on
    `app.state.flow_publisher`, so this module imports no route module
    (`test_studio_v1_importers`)."""

    async def __call__(self, flow_id: str, ctx: Any, deps: Any, authz: Any) -> Any: ...


template_updates_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])


# -- models -------------------------------------------------------------------


class StepChanges(BaseModel):
    added: list[str]
    removed: list[str]
    changed: list[str]


class TemplateUpdateOut(BaseModel):
    """Whether a flow is a managed template copy, and what an update holds."""

    managed: bool
    #: `unmanaged` | `current` | `available` | `dismissed` | `gone` (the
    #: gallery no longer ships the package).
    status: str
    flow_id: str
    install_id: str | None = None
    package: str | None = None
    installed_version: str | None = None
    available_version: str | None = None
    #: The draft differs from what the install wrote.
    edited: bool = False
    auto_update: bool = False
    #: What the new version changes, from the version installed.
    theirs: StepChanges | None = None
    #: What was changed here since the install.
    yours: StepChanges | None = None


class TemplateUpdateIn(BaseModel):
    action: Literal["take", "keep", "copy"]
    #: The version the person saw; refused if the gallery moved on since.
    version: str
    acknowledged_grants: bool = False


class TemplateUpdateResult(BaseModel):
    action: str
    #: The flow the person should look at next (the copy, for `copy`).
    flow_id: str
    install_id: str | None = None


class TemplateUpdatePage(BaseModel):
    items: list[TemplateUpdateOut]


class AppliedUpdate(BaseModel):
    package: str
    version: str
    flow_ids: list[str]
    published: list[str]
    #: Why a flow's publish did not activate (a gate held it, say).
    publish_errors: dict[str, str] = {}


class SkippedUpdate(BaseModel):
    package: str
    reason: Literal["edited", "needs_consent", "failed"]
    flow_ids: list[str]
    message: str | None = None


class ApplyUpdatesOut(BaseModel):
    applied: list[AppliedUpdate]
    skipped: list[SkippedUpdate]


class AutoUpdateIn(BaseModel):
    enabled: bool


# -- the gallery ------------------------------------------------------------------


@lru_cache(maxsize=64)
def _gallery_package(slug: str) -> Any:
    """The gallery package `slug`, parsed once per process: the gallery ships
    with the image, so it changes only on deploy. `None` when it is gone."""
    from tamtree_server.templates.api import _load_gallery_package
    from tamtree_server.templates.package_io import TemplateError, parse_package_zip

    try:
        return parse_package_zip(_load_gallery_package(slug))
    except (TemplateError, ApiError):
        return None


def _flow_spec(package: Any, slug: str) -> dict[str, Any] | None:
    for flow in package.by_kind("Flow"):
        if flow.metadata.name == slug:
            return dict(flow.spec)
    return None


# -- reading a flow's state ---------------------------------------------------------

_MANAGED_SQL = (
    "SELECT i.id AS install_id, i.package_name, i.package_version, i.source_ref AS gallery,"
    " i.auto_update, i.dismissed_version, i.bindings, r.slug, r.resource_id AS flow_id,"
    " r.base_definition, r.base_spec, f.draft_definition,"
    f" r.base_hash <> {HASH_SQL.format('f.draft_definition')} AS edited"
    " FROM template_install_resources r"
    " JOIN template_installs i ON i.id = r.install_id"
    " JOIN flows f ON f.id = r.resource_id"
    " WHERE r.kind = 'Flow' AND i.source_kind = 'gallery' AND r.base_hash IS NOT NULL"
)


async def _managed_rows(conn: AsyncConnection, flow_id: str | None = None) -> list[Any]:
    """The latest gallery install of each managed flow (of `flow_id` only,
    when given)."""
    where = " AND r.resource_id = :flow" if flow_id is not None else ""
    rows = (
        await conn.execute(
            text(f"{_MANAGED_SQL}{where} ORDER BY r.resource_id, i.created_at DESC"),
            {"flow": flow_id} if flow_id is not None else {},
        )
    ).all()
    latest: dict[str, Any] = {}
    for row in rows:  # newest install first, per flow
        latest.setdefault(str(row.flow_id), row)
    return list(latest.values())


def _state(row: Any) -> TemplateUpdateOut:
    package = _gallery_package(str(row.gallery))
    common: dict[str, Any] = {
        "managed": True,
        "flow_id": str(row.flow_id),
        "install_id": str(row.install_id),
        "package": row.package_name,
        "installed_version": row.package_version,
        "edited": bool(row.edited),
        "auto_update": bool(row.auto_update),
        "yours": StepChanges(**step_changes(row.base_definition, row.draft_definition)),
    }
    if package is None:
        return TemplateUpdateOut(status="gone", **common)
    version = str(package.manifest.metadata.version)
    if version == row.package_version:
        return TemplateUpdateOut(status="current", **common)
    theirs = StepChanges(**step_changes(row.base_spec, _flow_spec(package, str(row.slug))))
    status = "dismissed" if version == row.dismissed_version else "available"
    return TemplateUpdateOut(status=status, available_version=version, theirs=theirs, **common)


def _unmanaged(flow_id: str) -> TemplateUpdateOut:
    return TemplateUpdateOut(managed=False, status="unmanaged", flow_id=flow_id)


# -- installing ---------------------------------------------------------------------


async def _import(
    row: Any,
    request: Request,
    ctx: Any,
    deps: V1Deps,
    *,
    mode: Literal["install", "promote"],
    acknowledged: bool,
) -> Any:
    """Re-import the gallery package with the install's own bindings, through
    the import route itself (consent, collisions, provenance, audit)."""
    from tamtree_server.templates.api import DispositionIn, ImportRequest, import_template

    bindings = row.bindings if isinstance(row.bindings, dict) else json.loads(row.bindings or "{}")
    dispositions = (
        {f"flow:{row.slug}": DispositionIn(action="update", target_id=str(row.flow_id))}
        if mode == "promote"
        else {}
    )
    body = ImportRequest(
        gallery=str(row.gallery),
        mode=mode,
        credentials=dict(bindings.get("credentials") or {}),
        models=dict(bindings.get("models") or {}),
        dispositions=dispositions,
        acknowledged_grants=acknowledged,
    )
    try:
        return await import_template(body, request, ctx, deps)
    except ApiError as error:
        if error.code == "disposition_invalid" and mode == "promote":
            raise ApiError(
                409,
                "conflict",
                "A newer install of this template exists, so this copy cannot take the"
                " update in place. Install it as a copy instead.",
            ) from error
        raise


async def _current(deps: V1Deps, workspace_id: str, flow_id: str) -> Any:
    async with _tx(deps, workspace_id) as conn:
        rows = await _managed_rows(conn, flow_id)
    if not rows:
        raise ApiError(404, "not_found", f"flow {flow_id} is not a managed template")
    return rows[0]


# -- routes -------------------------------------------------------------------------


@template_updates_router.get("/flows/{flow_id}/template-update")
async def get_template_update(
    flow_id: str, ctx: WorkspaceDep, request: Request
) -> TemplateUpdateOut:
    """Whether this flow is a managed template copy, and whether a newer
    version waits, with what it changes and what was changed here."""
    deps = base_deps(request)
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = await _managed_rows(conn, flow_id)
    return _state(rows[0]) if rows else _unmanaged(flow_id)


@template_updates_router.post("/flows/{flow_id}/template-update")
async def act_on_template_update(
    flow_id: str, body: TemplateUpdateIn, ctx: WorkspaceDep, request: Request
) -> TemplateUpdateResult:
    """Take the update (a new draft on this flow), keep this copy (dismiss
    that version), or install the update as a copy."""
    deps = base_deps(request)
    row = await _current(deps, ctx.workspace_id, flow_id)
    state = _state(row)
    if state.available_version != body.version:
        raise ApiError(
            409, "conflict", "The template changed since you looked. Check the update again."
        )
    if body.action == "keep":
        async with _tx(deps, ctx.workspace_id) as conn:
            await conn.execute(
                text(
                    "UPDATE template_installs SET dismissed_version = :v"
                    " WHERE id = :id AND workspace_id = :ws"
                ),
                {"v": body.version, "id": row.install_id, "ws": ctx.workspace_id},
            )
        return TemplateUpdateResult(action="keep", flow_id=flow_id, install_id=str(row.install_id))
    mode: Literal["install", "promote"] = "promote" if body.action == "take" else "install"
    result = await _import(
        row, request, ctx, deps, mode=mode, acknowledged=body.acknowledged_grants
    )
    target = flow_id if body.action == "take" else str(result.flows.get(str(row.slug), flow_id))
    return TemplateUpdateResult(action=body.action, flow_id=target, install_id=result.install_id)


@template_updates_router.get("/templates/updates")
async def list_template_updates(ctx: WorkspaceDep, request: Request) -> TemplateUpdatePage:
    """Every managed flow with a newer version waiting (dismissed ones too,
    so they can be found again)."""
    deps = base_deps(request)
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = await _managed_rows(conn)
    states = [_state(row) for row in rows]
    return TemplateUpdatePage(items=[s for s in states if s.status in ("available", "dismissed")])


@template_updates_router.post("/templates/updates/apply")
async def apply_template_updates(
    ctx: WorkspaceDep, request: Request, authz: AuthzDep
) -> ApplyUpdatesOut:
    """Take every waiting update whose install's flows are all unedited, and
    publish them where the install has `auto_update`. An edited copy, or an
    update that needs consent, is left for a person, and reported."""
    publish_flow: FlowPublisher = request.app.state.flow_publisher
    deps = base_deps(request)
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = await _managed_rows(conn)
    by_install: dict[str, list[Any]] = {}
    for row in rows:
        if _state(row).status == "available":
            by_install.setdefault(str(row.install_id), []).append(row)
    applied: list[AppliedUpdate] = []
    skipped: list[SkippedUpdate] = []
    for install_rows in by_install.values():
        first = install_rows[0]
        flow_ids = [str(r.flow_id) for r in install_rows]
        version = str(_gallery_package(str(first.gallery)).manifest.metadata.version)
        if any(r.edited for r in install_rows):
            skipped.append(
                SkippedUpdate(package=first.package_name, reason="edited", flow_ids=flow_ids)
            )
            continue
        try:
            await _import(first, request, ctx, deps, mode="promote", acknowledged=False)
        except ApiError as error:
            reason: Literal["needs_consent", "failed"] = (
                "needs_consent" if error.code == "grants_not_acknowledged" else "failed"
            )
            skipped.append(
                SkippedUpdate(
                    package=first.package_name,
                    reason=reason,
                    flow_ids=flow_ids,
                    message=error.message,
                )
            )
            continue
        done = AppliedUpdate(
            package=first.package_name, version=version, flow_ids=flow_ids, published=[]
        )
        if first.auto_update:
            for flow_id in flow_ids:
                try:
                    await publish_flow(flow_id, ctx, deps, authz)
                    done.published.append(flow_id)
                except ApiError as error:
                    done.publish_errors[flow_id] = error.message
        applied.append(done)
    return ApplyUpdatesOut(applied=applied, skipped=skipped)


@template_updates_router.put("/templates/installs/{install_id}/auto-update")
async def set_template_auto_update(
    install_id: str, body: AutoUpdateIn, ctx: WorkspaceDep, request: Request
) -> AutoUpdateIn:
    """Whether "apply all" also publishes this install's updates."""
    try:
        install_id = str(uuid.UUID(install_id))
    except ValueError:
        raise ApiError(404, "not_found", f"install {install_id} not found") from None
    deps = base_deps(request)
    async with _tx(deps, ctx.workspace_id) as conn:
        updated = (
            await conn.execute(
                text(
                    "UPDATE template_installs SET auto_update = :on"
                    " WHERE id = :id AND workspace_id = :ws AND source_kind = 'gallery'"
                    " RETURNING id"
                ),
                {"on": body.enabled, "id": install_id, "ws": ctx.workspace_id},
            )
        ).first()
    if updated is None:
        raise ApiError(404, "not_found", f"install {install_id} is not a gallery install")
    return body

"""Widget builder API (`/api/widgets`) — studio CRUD.

A widget is a workspace's embeddable entry point onto a crew flow: a name, the
flow it drives, the origins allowed to embed it (allowlist), and a
secret-free display `config` (mode/theme/greeting/title) the runtime renders
from. The public runtime that visitors talk to lives in `widget_runtime.py`;
this router is the editor surface (authz matrix: editor, alongside the other
content CRUD).: the widget's creation path is the editor builder (form/
button widgets are v1.1, — v1.0 is `chat`).
"""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.authz import AuthzDep, flow_filter, require_on, resolve_ref
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["widgets_router"]

widgets_router = APIRouter(prefix="/api/widgets", dependencies=[Depends(require_workspace)])

WIDGET_TYPES = ("chat",)  # form/button = v1.1


def _normalize_origins(origins: list[str]) -> list[str]:
    """Keep `"*"` verbatim; otherwise require a scheme+host origin (no path) so
    the allowlist compares against the browser `Origin` header exactly."""
    cleaned: list[str] = []
    for raw in origins:
        origin = raw.strip().rstrip("/")
        if origin == "*":
            # On hosted, a wildcard lets any site on the internet spend
            # this workspace's runs through the widget; a self-host decides
            # that for itself.
            if Settings().is_hosted_profile():
                raise ApiError(
                    422,
                    "validation_error",
                    "list the sites this widget runs on — '*' isn't allowed on a hosted install",
                )
            cleaned.append(origin)
            continue
        if "://" not in origin or " " in origin:
            raise ApiError(422, "validation_error", f"invalid origin: {raw!r}")
        cleaned.append(origin)
    return list(dict.fromkeys(cleaned))  # de-dup, order-preserving


class WidgetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    flow_id: str = Field(min_length=1)
    widget_type: str = "chat"
    allowed_origins: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)
    rate_limit_rpm: int | None = Field(default=None, ge=1)
    is_active: bool = True

    @field_validator("widget_type")
    @classmethod
    def _known_type(cls, value: str) -> str:
        if value not in WIDGET_TYPES:
            raise ValueError(f"widget_type must be one of {WIDGET_TYPES}")
        return value


class WidgetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    allowed_origins: list[str] | None = None
    config: dict[str, Any] | None = None
    rate_limit_rpm: int | None = Field(default=None, ge=1)
    is_active: bool | None = None


class WidgetOut(BaseModel):
    id: str
    name: str
    flow_id: str
    widget_type: str
    allowed_origins: list[str]
    config: dict[str, Any]
    rate_limit_rpm: int | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


_WIDGET_SELECT = (
    "SELECT id, name, flow_id, widget_type, allowed_origins, config, rate_limit_rpm,"
    " is_active, created_at, updated_at FROM widgets"
)


def _widget_out(row: Any) -> WidgetOut:
    return WidgetOut(
        id=str(row.id),
        name=str(row.name),
        flow_id=str(row.flow_id),
        widget_type=str(row.widget_type),
        allowed_origins=list(row.allowed_origins or []),
        config=dict(row.config or {}),
        rate_limit_rpm=row.rate_limit_rpm,
        is_active=bool(row.is_active),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _load(deps: V1Deps, workspace_id: str, widget_id: str) -> WidgetOut:
    async with deps.db.begin() as conn:
        await set_tenant(conn, workspace_id)
        row = (
            await conn.execute(text(f"{_WIDGET_SELECT} WHERE id = :id"), {"id": widget_id})
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"widget {widget_id} not found")
    return _widget_out(row)


@widgets_router.get("")
async def list_widgets(ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep) -> list[WidgetOut]:
    scope, params = flow_filter(authz, "read:workspace", "flow_id")
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        rows = (
            await conn.execute(
                text(f"{_WIDGET_SELECT} WHERE {scope} ORDER BY created_at DESC"), params
            )
        ).all()
    return [_widget_out(row) for row in rows]


@widgets_router.post("", status_code=201)
async def create_widget(
    body: WidgetCreate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> WidgetOut:
    import json

    origins = _normalize_origins(body.allowed_origins)
    widget_id = str(uuid7())
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        flow = (
            await conn.execute(
                text("SELECT flow_type FROM flows f WHERE id = :id AND f.owner_kind IS NULL"),
                {"id": body.flow_id},
            )
        ).first()
        if flow is None:
            raise ApiError(404, "not_found", f"flow {body.flow_id} not found")
        require_on(authz, "write:flows", await resolve_ref(conn, "flow", body.flow_id))
        if flow.flow_type != "crew":
            raise ApiError(409, "conflict", "a chat widget requires a crew flow")
        await conn.execute(
            text(
                "INSERT INTO widgets (id, workspace_id, flow_id, name, widget_type,"
                " allowed_origins, config, rate_limit_rpm, is_active)"
                " VALUES (:id, :ws, :flow, :name, :type,"
                " :origins, :config, :rpm, :active)"
            ),
            {
                "id": widget_id,
                "ws": ctx.workspace_id,
                "flow": body.flow_id,
                "name": body.name,
                "type": body.widget_type,
                "origins": json.dumps(origins),
                "config": json.dumps(body.config),
                "rpm": body.rate_limit_rpm,
                "active": body.is_active,
            },
        )
    return await _load(deps, ctx.workspace_id, widget_id)


@widgets_router.get("/{widget_id}")
async def get_widget(widget_id: str, ctx: WorkspaceDep, deps: DepsDep) -> WidgetOut:
    return await _load(deps, ctx.workspace_id, widget_id)


@widgets_router.patch("/{widget_id}")
async def update_widget(
    widget_id: str, body: WidgetUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> WidgetOut:
    import json

    sets: list[str] = []
    params: dict[str, Any] = {"id": widget_id}
    if "name" in body.model_fields_set and body.name is not None:
        sets.append("name = :name")
        params["name"] = body.name
    if "allowed_origins" in body.model_fields_set and body.allowed_origins is not None:
        sets.append("allowed_origins = :origins")
        params["origins"] = json.dumps(_normalize_origins(body.allowed_origins))
    if "config" in body.model_fields_set and body.config is not None:
        sets.append("config = :config")
        params["config"] = json.dumps(body.config)
    if "rate_limit_rpm" in body.model_fields_set:
        sets.append("rate_limit_rpm = :rpm")
        params["rpm"] = body.rate_limit_rpm
    if "is_active" in body.model_fields_set and body.is_active is not None:
        sets.append("is_active = :active")
        params["active"] = body.is_active
    if not sets:
        return await _load(deps, ctx.workspace_id, widget_id)
    sets.append("updated_at = now()")
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        result = await conn.execute(
            text(f"UPDATE widgets SET {', '.join(sets)} WHERE id = :id"), params
        )
        if result.rowcount == 0:
            raise ApiError(404, "not_found", f"widget {widget_id} not found")
    return await _load(deps, ctx.workspace_id, widget_id)


@widgets_router.delete("/{widget_id}", status_code=204)
async def delete_widget(widget_id: str, ctx: WorkspaceDep, deps: DepsDep) -> None:
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        result = await conn.execute(text("DELETE FROM widgets WHERE id = :id"), {"id": widget_id})
        if result.rowcount == 0:
            raise ApiError(404, "not_found", f"widget {widget_id} not found")

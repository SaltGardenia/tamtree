"""Personas CRUD (`/api/personas`) — versioned markdown."""

from datetime import datetime
from typing import Protocol

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.flows.versioning import lock_parent, next_version
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["personas_router"]

personas_router = APIRouter(prefix="/api/personas", dependencies=[Depends(require_workspace)])


class PersonaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    content_md: str = ""


class PersonaUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    content_md: str | None = None


class PersonaOut(BaseModel):
    id: str
    name: str
    content_md: str
    version: int
    created_at: datetime
    updated_at: datetime


class PersonaPage(BaseModel):
    items: list[PersonaOut]


class PersonaRow(Protocol):
    id: object
    name: str
    content_md: str
    version: int
    created_at: datetime
    updated_at: datetime


def _persona_out(row: PersonaRow) -> PersonaOut:
    return PersonaOut(
        id=str(row.id),
        name=str(row.name),
        content_md=str(row.content_md or ""),
        version=int(row.version),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@personas_router.get("")
async def list_personas(ctx: WorkspaceDep, deps: DepsDep) -> PersonaPage:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT p.id, p.name, p.updated_at, p.created_at,"
                    " COALESCE(v.content_md, '') AS content_md,"
                    " COALESCE(v.version, 0) AS version"
                    " FROM personas p"
                    " LEFT JOIN persona_versions v ON v.id = p.active_version_id"
                    " ORDER BY p.name"
                )
            )
        ).all()
    return PersonaPage(items=[_persona_out(row) for row in rows])


@personas_router.post("", status_code=201)
async def create_persona(body: PersonaCreate, ctx: WorkspaceDep, deps: DepsDep) -> PersonaOut:
    persona_id = str(uuid7())
    version_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO personas (id, workspace_id, name) VALUES (:id, :workspace_id, :name)"
            ),
            {"id": persona_id, "workspace_id": ctx.workspace_id, "name": body.name},
        )
        await conn.execute(
            text(
                "INSERT INTO persona_versions"
                " (id, workspace_id, persona_id, version, content_md)"
                " VALUES (:id, :workspace_id, :persona_id, 1, :content_md)"
            ),
            {
                "id": version_id,
                "workspace_id": ctx.workspace_id,
                "persona_id": persona_id,
                "content_md": body.content_md,
            },
        )
        await conn.execute(
            text(
                "UPDATE personas SET active_version_id = :version_id, updated_at = now()"
                " WHERE id = :id"
            ),
            {"version_id": version_id, "id": persona_id},
        )
        row = (
            await conn.execute(
                text(
                    "SELECT p.id, p.name, p.created_at, p.updated_at,"
                    " v.content_md, v.version"
                    " FROM personas p"
                    " JOIN persona_versions v ON v.id = p.active_version_id"
                    " WHERE p.id = :id"
                ),
                {"id": persona_id},
            )
        ).first()
    if row is None:
        raise ApiError(500, "internal", "persona create failed")
    return _persona_out(row)


@personas_router.patch("/{persona_id}")
async def update_persona(
    persona_id: str, body: PersonaUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> PersonaOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        if not await lock_parent(conn, "personas", persona_id):
            raise ApiError(404, "not_found", f"persona {persona_id} not found")
        if body.name is not None:
            await conn.execute(
                text("UPDATE personas SET name = :name, updated_at = now() WHERE id = :id"),
                {"name": body.name, "id": persona_id},
            )
        if body.content_md is not None:
            version = await next_version(conn, "personas", persona_id)
            version_id = str(uuid7())
            await conn.execute(
                text(
                    "INSERT INTO persona_versions"
                    " (id, workspace_id, persona_id, version, content_md)"
                    " VALUES (:id, :workspace_id, :persona_id, :version, :content_md)"
                ),
                {
                    "id": version_id,
                    "workspace_id": ctx.workspace_id,
                    "persona_id": persona_id,
                    "version": version,
                    "content_md": body.content_md,
                },
            )
            await conn.execute(
                text(
                    "UPDATE personas SET active_version_id = :version_id, updated_at = now()"
                    " WHERE id = :id"
                ),
                {"version_id": version_id, "id": persona_id},
            )
        row = (
            await conn.execute(
                text(
                    "SELECT p.id, p.name, p.created_at, p.updated_at,"
                    " v.content_md, v.version"
                    " FROM personas p"
                    " LEFT JOIN persona_versions v ON v.id = p.active_version_id"
                    " WHERE p.id = :id"
                ),
                {"id": persona_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"persona {persona_id} not found")
    return _persona_out(row)


@personas_router.delete("/{persona_id}", status_code=204, response_class=Response)
async def delete_persona(persona_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        result = await conn.execute(
            text("DELETE FROM personas WHERE id = :id RETURNING id"), {"id": persona_id}
        )
        if result.first() is None:
            raise ApiError(404, "not_found", f"persona {persona_id} not found")
    return Response(status_code=204)

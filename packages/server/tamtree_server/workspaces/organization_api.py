"""Flow organization: `/api/projects`, `/api/folders`,
`/api/tags` — the CRUD surface for the tables that have existed since
migration 0002 with zero API.

Core semantics: purely organizational — no project-level ACLs (ee/).
Folders nest (`parent_id`, cycle-guarded) and optionally belong to a
project; tags are unique per workspace by name.

Folder invariant: a folder tree lives in one project.
Only a root folder chooses its project; a folder under a parent takes the
parent's, and a body naming a different one is refused (422). Changing a
root's project, or moving a folder, rewrites every descendant in the same
transaction. The authorization layer finds a flow's project through its
folder, so this keeps "which project is this flow in" a single answer. Flow assignment lives on
the studio flows surface (`PUT /api/flows/{id}/organization`). Deletion
side effects follow the 0002 FKs: deleting a folder cascades child folders
and nulls `flows.folder_id`; deleting a project nulls `folders.project_id`;
deleting a tag detaches it from every flow.
"""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.authz import Authz, AuthzDep, ResourceRef, project_filter
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["organization_router"]

organization_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

_MAX_FOLDER_DEPTH = 100  # cycle guard bound; also the practical nesting cap


# -- schemas ------------------------------------------------------------------


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None


class ProjectOut(BaseModel):
    id: str
    name: str
    description: str | None
    created_at: datetime
    updated_at: datetime


class ProjectList(BaseModel):
    items: list[ProjectOut]


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    parent_id: str | None = None
    project_id: str | None = None


class FolderOut(BaseModel):
    id: str
    name: str
    parent_id: str | None
    project_id: str | None
    created_at: datetime
    updated_at: datetime


class FolderList(BaseModel):
    items: list[FolderOut]


class TagIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class TagOut(BaseModel):
    id: str
    name: str
    created_at: datetime


class TagList(BaseModel):
    items: list[TagOut]


# -- projects -------------------------------------------------------------------


def _project_out(row: Any) -> ProjectOut:
    return ProjectOut(
        id=str(row.id),
        name=row.name,
        description=row.description,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@organization_router.get("/projects")
async def list_projects(deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep) -> ProjectList:
    scope, params = project_filter(authz, "read:workspace", "id")
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, name, description, created_at, updated_at"
                    f" FROM projects WHERE {scope} ORDER BY name"
                ),
                params,
            )
        ).all()
    return ProjectList(items=[_project_out(row) for row in rows])


@organization_router.post("/projects", status_code=201)
async def create_project(body: ProjectIn, deps: DepsDep, ctx: WorkspaceDep) -> ProjectOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO projects (id, workspace_id, name, description)"
                    " VALUES (:id, :ws, :name, :description)"
                    " RETURNING id, name, description, created_at, updated_at"
                ),
                {
                    "id": str(uuid7()),
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "description": body.description,
                },
            )
        ).one()
    return _project_out(row)


@organization_router.patch("/projects/{project_id}")
async def update_project(
    project_id: str, body: ProjectIn, deps: DepsDep, ctx: WorkspaceDep
) -> ProjectOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "UPDATE projects SET name = :name, description = :description,"
                    " updated_at = now() WHERE id = :id"
                    " RETURNING id, name, description, created_at, updated_at"
                ),
                {"id": project_id, "name": body.name, "description": body.description},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"project {project_id} not found")
    return _project_out(row)


@organization_router.delete("/projects/{project_id}", status_code=204)
async def delete_project(project_id: str, deps: DepsDep, ctx: WorkspaceDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        deleted = (
            await conn.execute(
                text("DELETE FROM projects WHERE id = :id RETURNING id"), {"id": project_id}
            )
        ).first()
    if deleted is None:
        raise ApiError(404, "not_found", f"project {project_id} not found")
    return Response(status_code=204)


# -- folders --------------------------------------------------------------------


def _folder_out(row: Any) -> FolderOut:
    return FolderOut(
        id=str(row.id),
        name=row.name,
        parent_id=str(row.parent_id) if row.parent_id is not None else None,
        project_id=str(row.project_id) if row.project_id is not None else None,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _check_folder_refs(
    conn: AsyncConnection, folder_id: str | None, body: FolderIn
) -> str | None:
    """Validate the body's references and return the folder's project.

    422 on a dangling parent/project reference (RLS makes a foreign
    workspace's id look nonexistent); 409 on a parent cycle. Under a parent
    the project is the parent's: a body naming a different one is 422,
    and naming none inherits it."""
    if body.project_id is not None:
        exists = (
            await conn.execute(
                text("SELECT 1 FROM projects WHERE id = :id"), {"id": body.project_id}
            )
        ).first()
        if exists is None:
            raise ApiError(422, "validation_error", f"project {body.project_id} not found")
    if body.parent_id is None:
        return body.project_id
    if body.parent_id == folder_id:
        raise ApiError(409, "conflict", "A folder cannot be its own parent")
    parent = (
        await conn.execute(
            text("SELECT project_id FROM folders WHERE id = :id"), {"id": body.parent_id}
        )
    ).first()
    if parent is None:
        raise ApiError(422, "validation_error", f"folder {body.parent_id} not found")
    project_id = str(parent.project_id) if parent.project_id is not None else None
    if body.project_id is not None and body.project_id != project_id:
        raise ApiError(
            422,
            "validation_error",
            "A folder inside another folder belongs to its parent's project;"
            " set the project on the top-level folder",
        )
    ancestor: str | None = body.parent_id
    for _ in range(_MAX_FOLDER_DEPTH):
        row = (
            await conn.execute(
                text("SELECT parent_id FROM folders WHERE id = :id"), {"id": ancestor}
            )
        ).first()
        if row is None:
            return project_id  # walked off the top of the tree — no cycle
        if folder_id is not None and str(row.parent_id) == folder_id:
            raise ApiError(409, "conflict", "Moving this folder would create a cycle")
        ancestor = str(row.parent_id) if row.parent_id is not None else None
        if ancestor is None:
            return project_id
    raise ApiError(409, "conflict", f"Folder nesting exceeds {_MAX_FOLDER_DEPTH} levels")


async def _set_descendant_projects(
    conn: AsyncConnection, folder_id: str, project_id: str | None
) -> int:
    """Give every folder below `folder_id` its project. Bounded like the
    cycle guard; returns the number of rows changed."""
    result = await conn.execute(
        text(
            "WITH RECURSIVE tree(id, depth) AS ("
            "  SELECT id, 1 FROM folders WHERE parent_id = :id"
            "  UNION ALL"
            "  SELECT f.id, t.depth + 1 FROM folders f JOIN tree t ON f.parent_id = t.id"
            "  WHERE t.depth < :max_depth"
            ")"
            " UPDATE folders SET project_id = :project_id, updated_at = now()"
            " WHERE id IN (SELECT id FROM tree)"
            " AND project_id IS DISTINCT FROM CAST(:project_id AS uuid)"
        ),
        {"id": folder_id, "project_id": project_id, "max_depth": _MAX_FOLDER_DEPTH},
    )
    return result.rowcount or 0


def _require_destination(authz: Authz, project_id: str | None) -> None:
    """`write:flows` on the project a folder ends up in. The route gate
    covered the source (the folder's current project) for an update. A folder
    in no project is for workspace-wide holders only."""
    if project_id is None:
        if not authz.wide("write:flows"):
            raise ApiError(
                403, "forbidden", "A folder outside every project needs workspace access"
            )
        return
    authz.require("write:flows", ResourceRef("project", project_id, project_id))


@organization_router.get("/folders")
async def list_folders(deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep) -> FolderList:
    scope, params = project_filter(authz, "read:workspace", "project_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, name, parent_id, project_id, created_at, updated_at"
                    f" FROM folders WHERE {scope} ORDER BY name"
                ),
                params,
            )
        ).all()
    return FolderList(items=[_folder_out(row) for row in rows])


@organization_router.post("/folders", status_code=201)
async def create_folder(
    body: FolderIn, deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep
) -> FolderOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        project_id = await _check_folder_refs(conn, None, body)
        _require_destination(authz, project_id)
        row = (
            await conn.execute(
                text(
                    "INSERT INTO folders (id, workspace_id, name, parent_id, project_id)"
                    " VALUES (:id, :ws, :name, :parent_id, :project_id)"
                    " RETURNING id, name, parent_id, project_id, created_at, updated_at"
                ),
                {
                    "id": str(uuid7()),
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "parent_id": body.parent_id,
                    "project_id": project_id,
                },
            )
        ).one()
    return _folder_out(row)


@organization_router.patch("/folders/{folder_id}")
async def update_folder(
    folder_id: str, body: FolderIn, deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep
) -> FolderOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        project_id = await _check_folder_refs(conn, folder_id, body)
        _require_destination(authz, project_id)
        row = (
            await conn.execute(
                text(
                    "UPDATE folders SET name = :name, parent_id = :parent_id,"
                    " project_id = :project_id, updated_at = now() WHERE id = :id"
                    " RETURNING id, name, parent_id, project_id, created_at, updated_at"
                ),
                {
                    "id": folder_id,
                    "name": body.name,
                    "parent_id": body.parent_id,
                    "project_id": project_id,
                },
            )
        ).first()
        if row is not None:
            await _set_descendant_projects(conn, folder_id, project_id)
    if row is None:
        raise ApiError(404, "not_found", f"folder {folder_id} not found")
    return _folder_out(row)


@organization_router.delete("/folders/{folder_id}", status_code=204)
async def delete_folder(folder_id: str, deps: DepsDep, ctx: WorkspaceDep) -> Response:
    """Child folders cascade; flows in the tree fall back to unfiled
    (`flows.folder_id` is ON DELETE SET NULL)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        deleted = (
            await conn.execute(
                text("DELETE FROM folders WHERE id = :id RETURNING id"), {"id": folder_id}
            )
        ).first()
    if deleted is None:
        raise ApiError(404, "not_found", f"folder {folder_id} not found")
    return Response(status_code=204)


# -- tags -----------------------------------------------------------------------


@organization_router.get("/tags")
async def list_tags(deps: DepsDep, ctx: WorkspaceDep) -> TagList:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(text("SELECT id, name, created_at FROM tags ORDER BY name"))
        ).all()
    return TagList(items=[TagOut(id=str(r.id), name=r.name, created_at=r.created_at) for r in rows])


@organization_router.post("/tags", status_code=201)
async def create_tag(body: TagIn, deps: DepsDep, ctx: WorkspaceDep) -> TagOut:
    try:
        async with _tx(deps, ctx.workspace_id) as conn:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO tags (id, workspace_id, name) VALUES (:id, :ws, :name)"
                        " RETURNING id, name, created_at"
                    ),
                    {"id": str(uuid7()), "ws": ctx.workspace_id, "name": body.name},
                )
            ).one()
    except IntegrityError as error:  # UNIQUE (workspace_id, name)
        raise ApiError(409, "conflict", f"A tag named '{body.name}' already exists") from error
    return TagOut(id=str(row.id), name=row.name, created_at=row.created_at)


@organization_router.delete("/tags/{tag_id}", status_code=204)
async def delete_tag(tag_id: str, deps: DepsDep, ctx: WorkspaceDep) -> Response:
    """Detaches the tag from every flow (`flow_tags` cascade)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        deleted = (
            await conn.execute(text("DELETE FROM tags WHERE id = :id RETURNING id"), {"id": tag_id})
        ).first()
    if deleted is None:
        raise ApiError(404, "not_found", f"tag {tag_id} not found")
    return Response(status_code=204)

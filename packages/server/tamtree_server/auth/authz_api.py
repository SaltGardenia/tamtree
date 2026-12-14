"""`POST /api/authz/check` (authz): may the caller do these things to these
resources?

The studio asks only when its session says `resource_scoped` (a policy that
grants per project); under the core's role table every answer is in
`MeOut.permissions` already and this route never fires. It is open to any
member (`ANY_MEMBER`): it answers about the caller's own grants and reveals
nothing about a resource the caller could not read. For a project-bearing
type, an unknown id, an id from another workspace (RLS) and a resource the
caller may not read all answer `false`, as does an unknown type or
permission. A shared type has no project, so its answer is whether the
permission is held at all.

One project query per resource type, `= ANY(:ids)`, whatever the number of
items (at most 200).

`GET /api/authz/roles` (authz) is the fixed-role reference the studio's
"Compare roles" dialog draws: every catalogue permission, in catalogue order,
with the roles whose default grants hold it. It describes the role table, not
the caller, and is the same for every workspace, so any member may read it.
"""

import uuid
from collections import defaultdict
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.auth.authz import RESOURCE_TYPES, Authz, AuthzDep, ResourceRef
from tamtree_server.auth.permissions import CATALOGUE, FIXED_ROLES, ROLE_PERMISSIONS
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import DepsDep

__all__ = ["authz_router"]

authz_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

MAX_CHECK_ITEMS = 200


class CheckItem(BaseModel):
    permission: str
    resource_type: str
    resource_id: str


class CheckIn(BaseModel):
    items: list[CheckItem] = Field(max_length=MAX_CHECK_ITEMS)


class CheckOut(BaseModel):
    #: One answer per item, in order.
    results: list[bool]


def _valid_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


async def _projects(
    conn: AsyncConnection, type_name: str, ids: list[str]
) -> dict[str, list[tuple[str | None, bool]]]:
    """id -> its `(project_id, linked)` rows. An id with no row is missing."""
    rtype = RESOURCE_TYPES[type_name]
    assert rtype.project_sql is not None
    # The per-id lookup, applied to every id at once.
    batched = rtype.project_sql.replace(":id", "q.id")
    rows = await conn.execute(
        text(
            "SELECT q.id AS rid, p.project_id, p.linked"
            " FROM unnest(CAST(:ids AS uuid[])) AS q(id)"
            f" CROSS JOIN LATERAL ({batched}) p"
        ),
        {"ids": ids},
    )
    found: dict[str, list[tuple[str | None, bool]]] = defaultdict(list)
    for row in rows:
        project = str(row.project_id) if row.project_id is not None else None
        found[str(row.rid)].append((project, bool(row.linked)))
    return found


async def _exists(conn: AsyncConnection, table: Literal["assets"], ids: list[str]) -> set[str]:
    rows = await conn.execute(
        text(f"SELECT id FROM {table} WHERE id = ANY(CAST(:ids AS uuid[]))"), {"ids": ids}
    )
    return {str(row.id) for row in rows}


def _answer(authz: Authz, item: CheckItem, rows: list[tuple[str | None, bool]] | None) -> bool:
    if rows is None:  # missing, or not a uuid
        return False
    if any(not linked for _, linked in rows):  # a shared row of an inheriting type
        return authz.can(item.permission)
    refs = [ResourceRef(item.resource_type, item.resource_id, p) for p, _ in rows]
    return any(authz.can_on(item.permission, ref) for ref in refs)


@authz_router.post("/authz/check")
async def check_access(
    body: CheckIn, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> CheckOut:
    by_type: dict[str, set[str]] = defaultdict(set)
    for item in body.items:
        if (
            item.permission in CATALOGUE
            and item.resource_type in RESOURCE_TYPES
            and _valid_uuid(item.resource_id)
        ):
            by_type[item.resource_type].add(item.resource_id)

    found: dict[tuple[str, str], list[tuple[str | None, bool]]] = {}
    if by_type:
        async with _tx(deps, ctx.workspace_id) as conn:
            for type_name, id_set in by_type.items():
                ids = sorted(id_set)
                if RESOURCE_TYPES[type_name].project_bearing:
                    rows = await _projects(conn, type_name, ids)
                    if type_name == "asset":
                        # An asset no run links has no row but exists:
                        # workspace-wide holders only.
                        for asset_id in await _exists(conn, "assets", ids):
                            rows.setdefault(asset_id, [(None, True)])
                    found.update({(type_name, rid): r for rid, r in rows.items()})
                # A shared type has no project; existence is the handler's
                # business, and holding the permission is the answer.
                else:
                    found.update({(type_name, rid): [(None, False)] for rid in ids})
    return CheckOut(
        results=[
            _answer(authz, item, found.get((item.resource_type, item.resource_id)))
            for item in body.items
        ]
    )


class RolePermissionOut(BaseModel):
    name: str
    area: str
    description: str
    #: The fixed roles that hold it, lowest first.
    roles: list[str]
    #: Also offered as an API-key scope (the key-creation screen lists these).
    api_scope: bool = False


class RolesOut(BaseModel):
    #: The fixed roles, lowest first. `none` is never offered, so not listed.
    roles: list[str]
    permissions: list[RolePermissionOut]


@authz_router.get("/authz/roles")
async def list_roles() -> RolesOut:
    return RolesOut(
        roles=list(FIXED_ROLES),
        permissions=[
            RolePermissionOut(
                name=perm.name,
                area=perm.area,
                description=perm.description,
                roles=[role for role in FIXED_ROLES if name in ROLE_PERMISSIONS[role]],
                api_scope=perm.v1_scope,
            )
            for name, perm in CATALOGUE.items()
        ],
    )

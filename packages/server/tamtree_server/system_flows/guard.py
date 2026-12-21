"""The route gate for generated flows (`flows.owner_kind IS NOT NULL`).

A generated flow is rebuilt from code before every run (Ask: `ask/api.py`
`_sync_definition`), and the person's choices live outside it. So the generic
flow routes, which are for flows a workspace wrote, must not reach one:

- an edit would be overwritten by the next message;
- a delete cascades to the person's assistant and their topics;
- a publish, run, test-run or replay would run it as the trusted `api`
  trigger, and Ask's own tools accept any run of an Ask flow;
- a read shows one person's assistant to anyone holding its id.

`check_route` runs in the route gate of both surfaces (`authz.enforce_studio_authz`
and the `/v1` `key_gate.scope_dependency`), after the permission check, so
every `/api` and `/v1` route is covered. It answers 404, never 403: the flow's
existence is not confirmed. `test_system_flow_guard.py` classifies every
route's parameters so a new one cannot skip it.
"""

from __future__ import annotations

import uuid

from fastapi import Request
from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import base_deps
from tamtree_server.system_flows.runs import may_see_run

#: SQL for "a flow the workspace wrote", over a `flows` row aliased `f`.
WORKSPACE_FLOW = "f.owner_kind IS NULL"

#: Routes that start a new run from an existing one. A run of a generated
#: flow is refused there; the other `run_id` routes act on the run itself
#: (read it, stop it, answer its approval), which Ask's own drawer needs, so
#: there only another member's run is refused (`runs.may_see_run`).
RERUN_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/v1/runs/{run_id}/replay"),
        ("POST", "/api/runs/{run_id}/try-on-draft"),
    }
)

_FLOW_SQL = text("SELECT f.owner_kind FROM flows f WHERE f.id = :id")
_RUN_SQL = text(
    "SELECT f.owner_kind, a.user_id FROM runs r JOIN flows f ON f.id = r.flow_id"
    " LEFT JOIN assistants a ON a.flow_id = f.id WHERE r.id = :id"
)
# A topic of a generated flow belongs to the member whose assistant it is.
_CONVERSATION_SQL = text(
    "SELECT f.owner_kind, a.user_id FROM conversations c JOIN flows f ON f.id = c.flow_id"
    " LEFT JOIN assistants a ON a.flow_id = f.id WHERE c.id = :id"
)


def _uuid(value: str | None) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None  # the handler answers its own 404


def _not_found(kind: str, value: str) -> ApiError:
    return ApiError(404, "not_found", f"{kind} {value} not found")


async def check_route(
    request: Request, workspace_id: str, principal: str | None, template: str
) -> None:
    """Refuse a request whose path names a generated flow, one of its runs
    (on a re-run route), another person's Ask run or another person's Ask
    topic. `principal` is the caller (`user:<id>` for a member); `None` when
    no one is signed in."""
    params = request.path_params
    flow_id = _uuid(params.get("flow_id"))
    conversation_id = _uuid(params.get("conversation_id"))
    run_id = _uuid(params.get("run_id"))
    if flow_id is None and conversation_id is None and run_id is None:
        return
    async with base_deps(request).db.begin() as conn:
        await set_tenant(conn, workspace_id)
        if flow_id is not None and await _generated(conn, _FLOW_SQL, flow_id):
            raise _not_found("flow", params["flow_id"])
        if run_id is not None:
            run = (await conn.execute(_RUN_SQL, {"id": run_id})).first()
            if run is not None and run.owner_kind is not None:
                rerun = (request.method, template) in RERUN_ROUTES
                owner = str(run.user_id) if run.user_id else None
                authz = getattr(request.state, "authz", None)
                if rerun or not may_see_run(authz, principal, run.owner_kind, owner):
                    raise _not_found("run", params["run_id"])
        if conversation_id is not None:
            row = (await conn.execute(_CONVERSATION_SQL, {"id": conversation_id})).first()
            owner = f"user:{row.user_id}" if row is not None and row.user_id else None
            mine = template.startswith("/api/") and principal is not None and principal == owner
            if row is not None and row.owner_kind is not None and not mine:
                raise _not_found("conversation", params["conversation_id"])


async def _generated(conn: AsyncConnection, sql: TextClause, resource_id: str) -> bool:
    owner_kind = (await conn.execute(sql, {"id": resource_id})).scalar_one_or_none()
    return owner_kind is not None

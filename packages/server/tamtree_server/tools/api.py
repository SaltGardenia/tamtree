"""Studio tools + MCP server registration (`/api/tools`, `/api/mcp-servers`)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from tamtree_ai.tools.mcp_client import assert_https_mcp_url
from tamtree_ai.tools.mcp_sync import sync_mcp_server
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.tools import ToolLimits, ToolRuntime, ToolSpec

from tamtree_server.auth.authz import AuthzDep, flow_filter
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.credentials.api import _provider, _validate_payload
from tamtree_server.credentials.builtin_types import merged_credential_types
from tamtree_server.credentials.envelope import credential_auth_headers
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["tools_router"]

tools_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

# Who may act on tools is decided by the route rules alone (`authz.py`):
# registering MCP servers and changing safety flags is `write:tools` (admin);
# the studio Inspector test-run is `run:flow` (editor).


async def _tool_runtime(request: Request, deps: V1Deps) -> ToolRuntime:
    """The composite ToolRuntime, built once per process and cached on app
    state. Same wiring the worker uses (`tool_runtime_wiring.build_tool_runtime`)
    so a test-run behaves identically to a real run."""
    runtime: ToolRuntime | None = getattr(request.app.state, "tool_runtime", None)
    if runtime is not None:
        return runtime
    if deps.crypto is None:
        raise ApiError(503, "unavailable", "Tool testing is not available here")
    from tamtree_server.tools.runtime_wiring import build_tool_runtime

    runtime = build_tool_runtime(db_engine=deps.db, registry=deps.registry, crypto=deps.crypto)
    request.app.state.tool_runtime = runtime
    return runtime


def _check_uuid(value: str, what: str) -> None:
    try:
        uuid.UUID(value)
    except ValueError as error:
        raise ApiError(422, "validation_error", f"invalid {what}") from error


async def _server_auth_headers(
    deps: V1Deps, workspace_id: str, credential_id: str | None
) -> dict[str, str]:
    """Resolve a server's stored credential into outbound auth headers. Reads
    the secret at call time (never persisted alongside the server) and lets the
    provider auto-refresh OAuth tokens on the way through."""
    if not credential_id:
        return {}
    async with _tx(deps, workspace_id) as conn:
        row = (
            await conn.execute(
                text("SELECT type::text FROM credentials WHERE id = :id AND workspace_id = :ws"),
                {"id": credential_id, "ws": workspace_id},
            )
        ).first()
    if row is None:
        return {}
    data = await _provider(deps).get(workspace_id, credential_id)
    # auth_kind, not the type name: a named type (`github_api`, `google_api`, a
    # contributed `linkedin_api`) otherwise matches no branch and the server
    # calls out with no Authorization header at all.
    spec = merged_credential_types(deps.registry).get(str(row.type))
    return credential_auth_headers(str(row.type), data, auth_kind=spec.auth_kind if spec else None)


class McpServerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2000)
    auth_type: Literal["none", "api_key", "bearer", "oauth2"] = "none"
    # Secret fields for the chosen auth type (e.g. {"api_key": "..."} or the
    # OAuth2 client_id/client_secret/authorize_url/token_url). Never echoed back.
    auth: dict[str, str] = Field(default_factory=dict)


class McpServerOut(BaseModel):
    id: str
    name: str
    url: str
    status: str
    description: str = ""
    last_sync_at: datetime | None
    last_error: str | None
    tool_count: int = 0
    auth_type: str = "none"
    credential_id: str | None = None
    # Derived from (credential_id, expects_auth) -- see `_auth_status`. Lets the
    # studio tell a genuinely public server from one whose credential was
    # deleted out from under it, which a NULL `credential_id` alone cannot.
    auth_status: Literal["linked", "unlinked", "public"] = "public"
    # Present only right after registering an OAuth2 server: the studio redirects
    # the browser here to complete sign-in, then re-syncs.
    authorize_url: str | None = None
    created_at: datetime
    updated_at: datetime


class McpServerPage(BaseModel):
    items: list[McpServerOut]


class McpServerUsageAgent(BaseModel):
    agent_id: str
    name: str


class McpServerUsagePage(BaseModel):
    items: list[McpServerUsageAgent]


class McpServerPatch(BaseModel):
    # Both fields are optional and read via `model_fields_set` (the
    # `AgentPatch.description` precedent), because omitted and explicit-null
    # mean different things here: omitting `credential_id` leaves the link
    # alone, while sending `null` deliberately unlinks it (this server is
    # public now). Linking a credential must not force the caller to resend
    # the hero lede, hence `description` losing its required status.
    description: str | None = Field(default=None, max_length=500)
    credential_id: str | None = None


# One projection for every place that returns an McpServerOut. `auth_type` comes
# from the linked credential's type ('none' when the server is public).
_MCP_SERVER_SELECT = (
    "SELECT s.id, s.name, s.url, s.status::text, s.description, s.last_sync_at,"
    " s.last_error, s.created_at, s.updated_at, s.credential_id, s.expects_auth,"
    " c.type::text AS auth_type,"
    " (SELECT count(*) FROM tools t WHERE t.mcp_server_id = s.id) AS tool_count"
    " FROM mcp_servers s LEFT JOIN credentials c ON c.id = s.credential_id"
)


def _auth_status(row: Any) -> Literal["linked", "unlinked", "public"]:
    """A NULL `credential_id` is ambiguous on its own -- `0070`'s `expects_auth`
    is what separates "public" from "lost its credential" (that migration
    carries the full rationale). `unlinked` is the one state worth warning
    about: the server is silently making unauthenticated calls."""
    if row["credential_id"]:
        return "linked"
    return "unlinked" if row["expects_auth"] else "public"


def _mcp_server_out(row: Any, *, authorize_url: str | None = None) -> McpServerOut:
    return McpServerOut(
        id=str(row["id"]),
        name=str(row["name"]),
        url=str(row["url"]),
        status=str(row["status"]),
        description=str(row["description"] or ""),
        last_sync_at=row["last_sync_at"],
        last_error=row["last_error"],
        tool_count=int(row["tool_count"]),
        auth_type=str(row["auth_type"]) if row["auth_type"] else "none",
        credential_id=str(row["credential_id"]) if row["credential_id"] else None,
        auth_status=_auth_status(row),
        authorize_url=authorize_url,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class ToolOut(BaseModel):
    id: str
    name: str
    description: str
    kind: str
    side_effecting: bool
    review_status: str
    mcp_server_id: str | None = None
    mcp_server_name: str | None = None
    endpoint: str | None = None
    entrypoint: str | None = None
    flow_id: str | None = None
    input_schema: dict[str, Any] = Field(default_factory=dict)
    egress_allowlist: list[str] = Field(default_factory=list)
    # MCP's own self-reported hints: sort/pre-select a human's bulk
    # review, never auto-downgrade `side_effecting`. Untrusted by definition.
    annotations: dict[str, bool] = Field(default_factory=dict)
    spec: ToolSpec


class ToolPage(BaseModel):
    items: list[ToolOut]
    # How many tools match the filters ignoring limit/offset, so a picker
    # can say "showing the first 50 of 612 — keep typing". Additive; callers that
    # only read `items` are unaffected.
    total: int = 0


# One projection for every place that returns a ToolOut (list + patch).
_TOOL_COLUMNS = (
    "t.id, t.name, t.description, t.kind::text, t.side_effecting,"
    " t.review_status::text, t.mcp_server_id, t.endpoint, t.entrypoint,"
    " t.mcp_tool_name, t.flow_id, t.input_schema, t.egress_allowlist, t.annotations,"
    " s.name AS mcp_server_name"
)
_TOOL_FROM = " FROM tools t LEFT JOIN mcp_servers s ON s.id = t.mcp_server_id"


class SyncResult(BaseModel):
    created: int
    updated: int
    pending_review: int
    total: int


def _tool_spec(row: Any) -> ToolSpec:
    return ToolSpec(
        id=str(row["id"]),
        kind=row["kind"],
        side_effecting=bool(row["side_effecting"]),
        endpoint=row.get("endpoint"),
        entrypoint=row.get("entrypoint") or row.get("mcp_tool_name"),
        mcp_server_id=str(row["mcp_server_id"]) if row.get("mcp_server_id") else None,
    )


def _tool_out(row: Any) -> ToolOut:
    schema = row["input_schema"]
    if isinstance(schema, str):
        schema = json.loads(schema)
    annotations = row["annotations"]
    if isinstance(annotations, str):
        annotations = json.loads(annotations)
    return ToolOut(
        id=str(row["id"]),
        name=str(row["name"]),
        description=str(row["description"] or ""),
        kind=str(row["kind"]),
        side_effecting=bool(row["side_effecting"]),
        review_status=str(row["review_status"]),
        mcp_server_id=str(row["mcp_server_id"]) if row["mcp_server_id"] else None,
        mcp_server_name=str(row["mcp_server_name"]) if row["mcp_server_name"] else None,
        endpoint=row.get("endpoint"),
        entrypoint=row.get("entrypoint") or row.get("mcp_tool_name"),
        flow_id=str(row["flow_id"]) if row.get("flow_id") else None,
        input_schema=schema if isinstance(schema, dict) else {},
        egress_allowlist=list(row["egress_allowlist"] or []),
        annotations=annotations if isinstance(annotations, dict) else {},
        spec=_tool_spec(row),
    )


_TOOL_STATUSES = {"approved", "pending_review", "suspended"}


_TOOL_LIMIT_MAX = 200
# `?mcp_server_id=none` — the tools with no MCP server behind them. The picker's
# "Built-in" group needs this as a server-side filter: at 40 servers of 15 tools,
# filtering a capped page client-side would show an empty group whenever the
# first page happens to be all MCP tools.
_NO_MCP_SERVER = "none"


def _split_ids(ids: list[str] | None) -> list[str]:
    """`ids` accepts either repeated params (`?ids=a&ids=b`) or one CSV value —
    `URLSearchParams` produces the first, hand-written links the second."""
    if not ids:
        return []
    values = [part.strip() for value in ids for part in value.split(",")]
    return [value for value in values if value]


@tools_router.get("/tools")
async def list_tools(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    status: str = "approved",
    q: str | None = None,
    mcp_server_id: str | None = None,
    ids: Annotated[list[str] | None, Query()] = None,
    limit: int | None = None,
    offset: int = 0,
) -> ToolPage:
    """Tools the workspace can use. Defaults to `approved` (what agents attach);
    `?status=all` also returns drifted/suspended tools for the review queue.

    The picker filters narrow this server-side so a workspace with 100 MCP
    servers never ships its whole catalog to the browser: `q` substring-matches
    name + description, `mcp_server_id` scopes to one source (the picker's lazy
    group expansion — `none` selects the tools with no server behind them, the
    "Built-in" group), `ids` bulk-hydrates a known set, and `limit`/`offset`
    window the result with `total` reporting the unwindowed match count.
    **A call with no new params behaves exactly as before** (every tool, ordered
    by name, unlimited) — ToolsPage and the catalog hooks are untouched.
    """
    if status != "all" and status not in _TOOL_STATUSES:
        raise ApiError(422, "validation_error", "invalid status filter")
    if limit is not None and not 1 <= limit <= _TOOL_LIMIT_MAX:
        raise ApiError(422, "validation_error", f"limit must be 1..{_TOOL_LIMIT_MAX}")
    if offset < 0:
        raise ApiError(422, "validation_error", "offset must be >= 0")

    # authz: a flow exposed as a tool is in its flow's project; every other
    # tool is shared.
    scope, params = flow_filter(authz, "read:workspace", "t.flow_id")
    where = f" WHERE t.workspace_id = :workspace_id AND (t.flow_id IS NULL OR {scope})"
    params["workspace_id"] = ctx.workspace_id
    if status != "all":
        where += " AND t.review_status = CAST(:status AS tool_review_status)"
        params["status"] = status
    if q:
        where += " AND (t.name ILIKE :q OR t.description ILIKE :q)"
        params["q"] = f"%{q}%"
    if mcp_server_id == _NO_MCP_SERVER:
        where += " AND t.mcp_server_id IS NULL"
    elif mcp_server_id:
        _check_uuid(mcp_server_id, "mcp_server_id")
        where += " AND t.mcp_server_id = :mcp_server_id"
        params["mcp_server_id"] = mcp_server_id
    id_list = _split_ids(ids)
    if id_list:
        for value in id_list:
            _check_uuid(value, "tool id")
        where += " AND t.id = ANY(CAST(:ids AS uuid[]))"
        params["ids"] = id_list

    window = ""
    if limit is not None:
        window = " LIMIT :limit OFFSET :offset"
        params["limit"] = limit
        params["offset"] = offset
    elif offset:
        window = " OFFSET :offset"
        params["offset"] = offset

    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            (
                await conn.execute(
                    text(
                        "SELECT " + _TOOL_COLUMNS + _TOOL_FROM + where + " ORDER BY t.name" + window
                    ),
                    params,
                )
            )
            .mappings()
            .all()
        )
        # Only a windowed request can have more matches than rows; otherwise the
        # count is free.
        total = len(rows)
        if window:
            total = int(
                (
                    await conn.execute(text("SELECT count(*)" + _TOOL_FROM + where), params)
                ).scalar_one()
            )
    return ToolPage(items=[_tool_out(row) for row in rows], total=total)


class ToolPatch(BaseModel):
    side_effecting: bool


@tools_router.patch("/tools/{tool_id}")
async def update_tool(tool_id: str, body: ToolPatch, ctx: WorkspaceDep, deps: DepsDep) -> ToolOut:
    """An admin marks a tool read-only (`side_effecting=false`) or
    needs-approval (`true`). Admins/owners only — it relaxes a safety gate."""
    _check_uuid(tool_id, "tool_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        result = await conn.execute(
            text(
                "UPDATE tools SET side_effecting = :se, updated_at = now()"
                " WHERE id = :id AND workspace_id = :workspace_id"
            ),
            {"se": body.side_effecting, "id": tool_id, "workspace_id": ctx.workspace_id},
        )
        if result.rowcount == 0:
            raise ApiError(404, "not_found", "Tool not found")
        row = (
            (
                await conn.execute(
                    text("SELECT " + _TOOL_COLUMNS + _TOOL_FROM + " WHERE t.id = :id"),
                    {"id": tool_id},
                )
            )
            .mappings()
            .one()
        )
    return _tool_out(row)


class ToolTestRequest(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    confirm_side_effects: bool = False


class ToolTestResult(BaseModel):
    ok: bool
    output: dict[str, Any] | None = None
    error: str | None = None
    duration_ms: int
    deduplicated: bool = False


@tools_router.post("/tools/{tool_id}/test")
async def test_tool(
    tool_id: str,
    body: ToolTestRequest,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> ToolTestResult:
    """Studio Inspector (trusted channel): run a tool once with the given
    input through the same runtime the worker uses. Side-effecting tools require
    an explicit confirmation and execute under a fresh idempotency key."""
    _check_uuid(tool_id, "tool_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT id, kind::text, side_effecting, endpoint, entrypoint,"
                        " mcp_tool_name, mcp_server_id, review_status::text FROM tools"
                        " WHERE id = :id AND workspace_id = :workspace_id"
                    ),
                    {"id": tool_id, "workspace_id": ctx.workspace_id},
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise ApiError(404, "not_found", "Tool not found")
    if row["review_status"] != "approved":
        raise ApiError(409, "conflict", "This tool is pending review — approve it before testing")

    spec = _tool_spec(row)
    idempotency_key: str | None = None
    if spec.side_effecting:
        if not body.confirm_side_effects:
            raise ApiError(
                422,
                "confirmation_required",
                "This tool performs a real action — confirm to run it",
            )
        idempotency_key = f"test:{tool_id}:{uuid7()}"

    runtime = await _tool_runtime(request, deps)
    result = await runtime.execute(
        spec,
        body.input,
        workspace_id=ctx.workspace_id,
        idempotency_key=idempotency_key,
        limits=ToolLimits(),
    )
    return ToolTestResult(
        ok=result.ok,
        output=result.output,
        error=result.error,
        duration_ms=result.duration_ms,
        deduplicated=result.deduplicated,
    )


@tools_router.get("/mcp-servers")
async def list_mcp_servers(ctx: WorkspaceDep, deps: DepsDep) -> McpServerPage:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            (
                await conn.execute(
                    text(_MCP_SERVER_SELECT + " WHERE s.workspace_id = :ws ORDER BY s.name"),
                    {"ws": ctx.workspace_id},
                )
            )
            .mappings()
            .all()
        )
    return McpServerPage(items=[_mcp_server_out(row) for row in rows])


class McpServerRollupItem(BaseModel):
    server_id: str
    tool_count: int
    needs_review_count: int
    side_effecting_count: int
    agents_using: int
    # Spike (2026-08-01): GREEN — `run_events.payload->>
    # 'target'` is the tool's id verbatim for every `act_type='tool'` event,
    # so this join needs no new table.
    calls: int
    calls_by_day: list[int]  # `days` buckets, UTC, oldest -> newest, zero-filled
    last_call_at: datetime | None


class McpServerRollupTotals(BaseModel):
    servers_total: int
    servers_healthy: int
    servers_attention: int  # error | pending_review | never synced | stale 30d+
    tools_total: int  # MCP-sourced tools only
    needs_review_total: int
    calls: int


class McpServerRollup(BaseModel):
    window_days: int
    totals: McpServerRollupTotals
    items: list[McpServerRollupItem]


_ROLLUP_SERVERS_TOTALS = (
    "SELECT count(*) AS servers_total,"
    " count(*) filter (where status = 'healthy') AS servers_healthy,"
    " count(*) filter (where status != 'healthy' OR last_sync_at IS NULL"
    "   OR last_sync_at < now() - interval '30 days') AS servers_attention"
    " FROM mcp_servers WHERE workspace_id = :ws"
)

_ROLLUP_TOOLS_TOTALS = (
    "SELECT count(*) AS tools_total,"
    " count(*) filter (where review_status != 'approved') AS needs_review_total"
    " FROM tools WHERE workspace_id = :ws AND mcp_server_id IS NOT NULL"
)

# One row per server (LEFT JOIN from the full `mcp_servers` set), zero by
# default -- a server with no tools synced yet still gets a row.
_ROLLUP_TOOL_COUNTS = (
    "SELECT s.id AS server_id, COALESCE(tc.tool_count, 0) AS tool_count,"
    " COALESCE(tc.needs_review_count, 0) AS needs_review_count,"
    " COALESCE(tc.side_effecting_count, 0) AS side_effecting_count"
    " FROM mcp_servers s"
    " LEFT JOIN ("
    "   SELECT mcp_server_id, count(*) AS tool_count,"
    "   count(*) filter (where review_status != 'approved') AS needs_review_count,"
    "   count(*) filter (where side_effecting) AS side_effecting_count"
    "   FROM tools WHERE workspace_id = :ws AND mcp_server_id IS NOT NULL"
    "   GROUP BY mcp_server_id"
    " ) tc ON tc.mcp_server_id = s.id"
    " WHERE s.workspace_id = :ws"
)

# ACTIVE-graph scan, mirroring `agents_api.py`'s
# `_REFERENCED_BY_FLOWS`: distinct agents whose *active* version attaches a
# tool of this server.
_ROLLUP_AGENTS_USING = (
    "SELECT t.mcp_server_id AS server_id, count(DISTINCT a.id) AS agents_using"
    " FROM agents a"
    " JOIN agent_tools at ON at.agent_version_id = a.active_version_id"
    " JOIN tools t ON t.id = at.tool_id"
    " WHERE a.workspace_id = :ws AND t.mcp_server_id IS NOT NULL"
    " GROUP BY t.mcp_server_id"
)

# `act.target` is the tool's id for every `act_type='tool'` event (spike,
# GREEN) -- but it is whatever string the model asked to call, so an
# unrecognised/hallucinated call can land a non-uuid target (`nodes.py:
# _call_tool` emits the `act` event before checking whether the name resolved
# to a tool). The uuid-shaped filter drops those rows *before* the cast, so
# one bad call can't 500 the whole rollup.
_UUID_TARGET = (
    "payload->>'target' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
)
_ACTS_CTE = (
    "acts AS ("
    "  SELECT (payload->>'target')::uuid AS tool_id, created_at"
    "  FROM run_events"
    "  WHERE workspace_id = :ws AND event = 'act' AND payload->>'act_type' = 'tool'"
    f"    AND {_UUID_TARGET}"
    "    AND created_at >= now() - make_interval(days => :days)"
    ")"
)

_ROLLUP_CALLS_TOTALS = (
    f"WITH {_ACTS_CTE}"
    " SELECT t.mcp_server_id AS server_id, count(*) AS calls, max(a.created_at) AS last_call_at"
    " FROM acts a JOIN tools t ON t.id = a.tool_id"
    " WHERE t.mcp_server_id IS NOT NULL"
    " GROUP BY t.mcp_server_id"
)

# Every server x every day in the window, zero-filled -- a shorter array
# would silently shift the client's sparkline (mirrors `_ROLLUP_RUNS_BY_DAY`).
_ROLLUP_CALLS_BY_DAY = (
    f"WITH {_ACTS_CTE},"
    " server_acts AS ("
    "   SELECT t.mcp_server_id, (a.created_at AT TIME ZONE 'UTC')::date AS day, count(*) AS calls"
    "   FROM acts a JOIN tools t ON t.id = a.tool_id"
    "   WHERE t.mcp_server_id IS NOT NULL"
    "   GROUP BY t.mcp_server_id, day"
    " ), day_series AS ("
    "   SELECT generate_series("
    "     (now() AT TIME ZONE 'UTC')::date - (:days - 1),"
    "     (now() AT TIME ZONE 'UTC')::date,"
    "     interval '1 day'"
    "   )::date AS day"
    " )"
    " SELECT s.id AS server_id, d.day, COALESCE(sa.calls, 0) AS calls"
    " FROM mcp_servers s"
    " CROSS JOIN day_series d"
    " LEFT JOIN server_acts sa ON sa.mcp_server_id = s.id AND sa.day = d.day"
    " WHERE s.workspace_id = :ws"
    " ORDER BY s.id, d.day"
)


# Registered ahead of `/{server_id}` below -- Starlette matches routes in
# registration order, and `/{server_id}` would otherwise swallow `/rollup` as
# server_id="rollup" (same trap `agents_api.py:get_agents_rollup` documents).
@tools_router.get("/mcp-servers/rollup")
async def get_mcp_servers_rollup(
    ctx: WorkspaceDep, deps: DepsDep, days: int = Query(7, ge=1, le=90)
) -> McpServerRollup:
    params = {"ws": ctx.workspace_id, "days": days}
    async with _tx(deps, ctx.workspace_id) as conn:
        servers_totals = (await conn.execute(text(_ROLLUP_SERVERS_TOTALS), params)).one()
        tools_totals = (await conn.execute(text(_ROLLUP_TOOLS_TOTALS), params)).one()
        tool_count_rows = (await conn.execute(text(_ROLLUP_TOOL_COUNTS), params)).all()
        agents_using_rows = (await conn.execute(text(_ROLLUP_AGENTS_USING), params)).all()
        calls_rows = (await conn.execute(text(_ROLLUP_CALLS_TOTALS), params)).all()
        day_rows = (await conn.execute(text(_ROLLUP_CALLS_BY_DAY), params)).all()

    agents_using_by_id = {str(row.server_id): int(row.agents_using) for row in agents_using_rows}
    calls_by_id = {str(row.server_id): (int(row.calls), row.last_call_at) for row in calls_rows}
    calls_by_day: dict[str, list[int]] = {}
    for row in day_rows:
        calls_by_day.setdefault(str(row.server_id), []).append(int(row.calls))

    items = [
        McpServerRollupItem(
            server_id=str(row.server_id),
            tool_count=int(row.tool_count),
            needs_review_count=int(row.needs_review_count),
            side_effecting_count=int(row.side_effecting_count),
            agents_using=agents_using_by_id.get(str(row.server_id), 0),
            calls=calls_by_id.get(str(row.server_id), (0, None))[0],
            calls_by_day=calls_by_day.get(str(row.server_id), [0] * days),
            last_call_at=calls_by_id.get(str(row.server_id), (0, None))[1],
        )
        for row in tool_count_rows
    ]
    return McpServerRollup(
        window_days=days,
        totals=McpServerRollupTotals(
            servers_total=int(servers_totals.servers_total),
            servers_healthy=int(servers_totals.servers_healthy),
            servers_attention=int(servers_totals.servers_attention),
            tools_total=int(tools_totals.tools_total),
            needs_review_total=int(tools_totals.needs_review_total),
            calls=sum(item.calls for item in items),
        ),
        items=items,
    )


@tools_router.get("/mcp-servers/{server_id}")
async def get_mcp_server(server_id: str, ctx: WorkspaceDep, deps: DepsDep) -> McpServerOut:
    _check_uuid(server_id, "server_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            (
                await conn.execute(
                    text(_MCP_SERVER_SELECT + " WHERE s.id = :id AND s.workspace_id = :ws"),
                    {"id": server_id, "ws": ctx.workspace_id},
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise ApiError(404, "not_found", "MCP server not found")
    return _mcp_server_out(row)


# Distinct agents whose *active* version attaches a tool of this server —
# same active-graph rule as `agents_api.py:get_agent_usage` (drafts don't
# count as live usage). The detail-page rail's "Used by" list; the rollup's
# `agents_using` is the count-only sibling of this same join.
_SERVER_USAGE_SELECT = (
    "SELECT DISTINCT a.id AS agent_id, a.name"
    " FROM agents a"
    " JOIN agent_tools at ON at.agent_version_id = a.active_version_id"
    " JOIN tools t ON t.id = at.tool_id"
    " WHERE a.workspace_id = :ws AND t.mcp_server_id = :server_id"
    " ORDER BY a.name"
)


@tools_router.get("/mcp-servers/{server_id}/usage")
async def get_mcp_server_usage(
    server_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> McpServerUsagePage:
    _check_uuid(server_id, "server_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(_SERVER_USAGE_SELECT), {"ws": ctx.workspace_id, "server_id": server_id}
            )
        ).all()
    return McpServerUsagePage(
        items=[McpServerUsageAgent(agent_id=str(row.agent_id), name=str(row.name)) for row in rows]
    )


@tools_router.post("/mcp-servers", status_code=201)
async def create_mcp_server(
    body: McpServerCreate, ctx: WorkspaceDep, deps: DepsDep
) -> McpServerOut:
    """Register an MCP server (`write:tools`, admin by default). For a
    private server we first store the secret as a credential, then sync with
    its auth headers. OAuth2
    servers defer the sync until the browser completes the returned authorize
    URL (there is no access token yet)."""
    try:
        url = assert_https_mcp_url(body.url)
    except ValueError as error:
        raise ApiError(422, "validation_error", str(error)) from error
    if body.auth_type != "none":
        _validate_payload(deps, body.auth_type, body.auth)
    if (
        body.auth_type == "oauth2"
        and urlparse(body.auth.get("authorize_url", "")).scheme != "https"
    ):
        # The browser is later 302'd to this URL (`start_oauth_authorize`), so
        # only a real https sign-in page is accepted.
        raise ApiError(422, "validation_error", "authorize_url must be an https URL")

    server_id = str(uuid7())
    credential_id: str | None = None
    authorize_url: str | None = None
    headers: dict[str, str] = {}
    defer_sync = body.auth_type == "oauth2"

    async with _tx(deps, ctx.workspace_id) as conn:
        if body.auth_type != "none":
            try:
                credential_id = await _provider(deps).create(
                    conn,
                    ctx.workspace_id,
                    name=f"MCP · {body.name.strip()}",
                    type_=body.auth_type,
                    data=body.auth,
                )
            except IntegrityError as error:
                raise ApiError(
                    409, "conflict", "a credential for that server name already exists"
                ) from error
            if body.auth_type in ("api_key", "bearer"):
                headers = credential_auth_headers(body.auth_type, body.auth)
            if defer_sync:
                authorize_url = f"/api/credentials/{credential_id}/authorize"

        await conn.execute(
            text(
                "INSERT INTO mcp_servers"
                " (id, workspace_id, name, url, credential_id, expects_auth)"
                " VALUES (:id, :workspace_id, :name, :url, :credential_id, :expects_auth)"
            ),
            {
                "id": server_id,
                "workspace_id": ctx.workspace_id,
                "name": body.name.strip(),
                "url": url,
                "credential_id": credential_id,
                # Recorded at birth so that if this credential is later deleted
                # the server reports `unlinked`, not `public` (migration 0070).
                "expects_auth": body.auth_type != "none",
            },
        )
        if not defer_sync:
            try:
                await sync_mcp_server(
                    conn,
                    workspace_id=ctx.workspace_id,
                    server_id=server_id,
                    url=url,
                    headers=headers,
                    block_private=Settings().egress_block_private_effective(),
                )
            except Exception as error:
                await conn.execute(
                    text(
                        "UPDATE mcp_servers SET status = 'error', last_error = :error,"
                        " updated_at = now() WHERE id = :id"
                    ),
                    {"id": server_id, "error": str(error)[:500]},
                )
                raise ApiError(502, "upstream_error", f"MCP sync failed: {error}") from error
        row = (
            (
                await conn.execute(
                    text(_MCP_SERVER_SELECT + " WHERE s.id = :id"),
                    {"id": server_id},
                )
            )
            .mappings()
            .one()
        )
    return _mcp_server_out(row, authorize_url=authorize_url)


@tools_router.post("/mcp-servers/{server_id}/sync")
async def resync_mcp_server(server_id: str, ctx: WorkspaceDep, deps: DepsDep) -> SyncResult:
    _check_uuid(server_id, "server_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT url, credential_id FROM mcp_servers"
                        " WHERE id = :id AND workspace_id = :workspace_id"
                    ),
                    {"id": server_id, "workspace_id": ctx.workspace_id},
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError(404, "not_found", "MCP server not found")
        credential_id = str(row["credential_id"]) if row["credential_id"] else None
        headers = await _server_auth_headers(deps, ctx.workspace_id, credential_id)
        try:
            stats = await sync_mcp_server(
                conn,
                workspace_id=ctx.workspace_id,
                server_id=server_id,
                url=str(row["url"]),
                headers=headers,
                block_private=Settings().egress_block_private_effective(),
            )
        except Exception as error:
            await conn.execute(
                text(
                    "UPDATE mcp_servers SET status = 'error', last_error = :error,"
                    " updated_at = now() WHERE id = :id"
                ),
                {"id": server_id, "error": str(error)[:500]},
            )
            raise ApiError(502, "upstream_error", f"MCP sync failed: {error}") from error
    return SyncResult(**stats)


@tools_router.post("/mcp-servers/{server_id}/approve")
async def approve_mcp_tools(server_id: str, ctx: WorkspaceDep, deps: DepsDep) -> SyncResult:
    """Re-approve tools after rug-pull drift."""
    _check_uuid(server_id, "server_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            (
                await conn.execute(
                    text(
                        "SELECT id, name, description, input_schema, annotations FROM tools"
                        " WHERE mcp_server_id = :server_id AND workspace_id = :workspace_id"
                        " AND review_status = 'pending_review'"
                    ),
                    {"server_id": server_id, "workspace_id": ctx.workspace_id},
                )
            )
            .mappings()
            .all()
        )
        for row in rows:
            schema = row["input_schema"]
            if isinstance(schema, str):
                schema = json.loads(schema)
            annotations = row["annotations"]
            if isinstance(annotations, str):
                annotations = json.loads(annotations)
            snapshot = {
                "name": str(row["name"]),
                "description": str(row["description"] or ""),
                "inputSchema": schema if isinstance(schema, dict) else {},
                "annotations": annotations if isinstance(annotations, dict) else {},
            }
            await conn.execute(
                text(
                    "UPDATE tools SET approved_snapshot = CAST(:snapshot AS jsonb),"
                    " review_status = 'approved', updated_at = now() WHERE id = :id"
                ),
                {"id": str(row["id"]), "snapshot": json.dumps(snapshot)},
            )
        await conn.execute(
            text(
                "UPDATE mcp_servers SET status = 'healthy', updated_at = now()"
                " WHERE id = :id AND workspace_id = :workspace_id"
            ),
            {"id": server_id, "workspace_id": ctx.workspace_id},
        )
    return SyncResult(created=0, updated=len(rows), pending_review=0, total=len(rows))


@tools_router.delete("/mcp-servers/{server_id}", status_code=204)
async def delete_mcp_server(server_id: str, ctx: WorkspaceDep, deps: DepsDep) -> None:
    _check_uuid(server_id, "server_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        result = await conn.execute(
            text("DELETE FROM mcp_servers WHERE id = :id AND workspace_id = :workspace_id"),
            {"id": server_id, "workspace_id": ctx.workspace_id},
        )
        if result.rowcount == 0:
            raise ApiError(404, "not_found", "MCP server not found")


@tools_router.patch("/mcp-servers/{server_id}")
async def update_mcp_server(
    server_id: str, body: McpServerPatch, ctx: WorkspaceDep, deps: DepsDep
) -> McpServerOut:
    """The detail page's inline-editable description, and the credential link.
    Admin only, same footing as every other MCP-server mutation.

    Relinking exists because `0016`'s `ON DELETE SET NULL` means deleting a
    credential silently unlinks every server using it, and until now *nothing*
    could put the link back -- the only recovery was disconnect + reconnect,
    which discards the server's synced tools and their approval state.

    Both fields are keyed on `model_fields_set` so an omitted key leaves its
    column alone; see `McpServerPatch`."""
    _check_uuid(server_id, "server_id")
    fields = body.model_fields_set
    assignments = ["updated_at = now()"]
    params: dict[str, Any] = {"id": server_id, "workspace_id": ctx.workspace_id}

    if "description" in fields:
        assignments.append("description = :description")
        # `null` is not a way to clear this column -- `0069` made it NOT NULL
        # DEFAULT '' precisely so the frontend has one falsy check, not two.
        params["description"] = body.description or ""

    if "credential_id" in fields:
        if body.credential_id is not None:
            _check_uuid(body.credential_id, "credential_id")
        assignments.append("credential_id = :credential_id")
        params["credential_id"] = body.credential_id
        # Linking says "this server has auth"; an explicit unlink says "this
        # server is public now". A credential *deleted* out from under the
        # server takes neither branch, so `expects_auth` stays true and the
        # server reads `unlinked` rather than silently claiming to be public.
        assignments.append("expects_auth = :expects_auth")
        params["expects_auth"] = body.credential_id is not None

    async with _tx(deps, ctx.workspace_id) as conn:
        if body.credential_id is not None and "credential_id" in fields:
            # Scoped to the workspace: a credential from another tenant must
            # 404 rather than link (RLS would hide the row from the read side
            # anyway, leaving a link that resolves to no auth headers at all).
            owned = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM credentials WHERE id = :id AND workspace_id = :workspace_id"
                    ),
                    {"id": body.credential_id, "workspace_id": ctx.workspace_id},
                )
            ).first()
            if owned is None:
                raise ApiError(404, "not_found", "credential not found")

        result = await conn.execute(
            text(
                f"UPDATE mcp_servers SET {', '.join(assignments)}"
                " WHERE id = :id AND workspace_id = :workspace_id"
            ),
            params,
        )
        if result.rowcount == 0:
            raise ApiError(404, "not_found", "MCP server not found")
        row = (
            (
                await conn.execute(
                    text(_MCP_SERVER_SELECT + " WHERE s.id = :id"),
                    {"id": server_id},
                )
            )
            .mappings()
            .one()
        )
    return _mcp_server_out(row)

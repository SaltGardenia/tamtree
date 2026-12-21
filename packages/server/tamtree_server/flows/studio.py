"""Studio flow surface (`/api/flows…`, session auth):
draft persistence for the editor, draft test-runs, the run event stream as
SSE, per-node output reads for the output drawer, the executions list, and
the publish + activation lifecycle.

This module holds the flows themselves (create, list, rollup, read, save,
delete, duplicate, publish, activate). The rest is split by resource, each
module with its own router that `app.py` mounts after this one:

- `triggers_api`: triggers, digests, schedule preview, poll samples.
- `versions_api`: versions, agent drift, promotion gates.
- `drafts_api`: the edit lock and draft history.
- `draft_test_api`: test runs, the run plan, previews, test step.
- `step_code_api`: a step's packages, contract, webhook capture, code tools.
- `runs.api`, `runs.conversations_api`: the run views, SSE, conversations.

Shared models and helpers live in `studio_shared`.

Lifecycle (versioning): `draft_definition` is mutable; **publish** copies
it into an immutable `flow_versions` row and moves `active_version_id`; the
 promotion gate is checked here once eval suites exist — with no
gate-attached suites the gate passes vacuously. **Activate** turns the
published version's triggers on (registration seam in `triggers.py`); flows
without a published version cannot activate.

Draft test-run: the current `flows.draft_definition` is snapshotted
into the object store under `draft_definition_key(ws, run_id)` — recorded on
the run as `input_ref` — and the run starts with `flow_version = 0`, so the
worker executes exactly what was tested even while the draft keeps changing.
An optional trigger payload is staged alongside it under
`trigger_input_key(ws, run_id)`, so a trigger-rooted draft can be tested with
real input instead of the empty item a payload-less manual run produces.

SSE: `GET /api/runs/{id}/stream` serves the lifecycle stream with
`Last-Event-ID` replay (the Redis Stream entry ID is the SSE `id:`). Long-
finished runs whose stream has expired fall back to `GET …/steps`
(table row ⑥) — the stream endpoint caps its wait instead of hanging.

Unlike `/v1` (fixed bootstrap workspace until), every handler here
scopes to the session's workspace: the RLS GUC is set per-transaction and
each query also filters by `workspace_id` (belt and braces).
"""

import json
import logging
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import FlowDefinition
from tamtree_kernel.ids import uuid7

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.authz import (
    Authz,
    AuthzDep,
    flow_filter,
    folder_filter,
    require_on,
    resolve_ref,
)
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.code.packages import sync_code_packages
from tamtree_server.flows.draft_history import check_draft_base
from tamtree_server.flows.edit_lock import (
    check_edit_lock,
    read_edit_lock,
)
from tamtree_server.flows.publishing import dispatch_promotion, stage_publish
from tamtree_server.flows.refs import check_flow_references
from tamtree_server.flows.studio_shared import (
    _FLOW_SELECT,
    EditSessionDep,
    StudioFlowOut,
    StudioFlowSummary,
    _edit_lock_out,
    _fetch_flow,
    _fetch_published_definition,
    _flow_out,
    _flow_routing,
    _flow_summary,
    _guard_draft_write,
    _session_user_id,
    _write_draft,
)
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.platform.keyset import (
    decode_cursor,
    encode_cursor,
)
from tamtree_server.runs.digests import (
    cancel_digest_workflows,
    delete_digest_items,
    digest_names_in,
    resume_digest_workflows,
    waiting_digest_keys,
)
from tamtree_server.runs.triggers import (
    deregister_flow_triggers,
    register_flow_triggers,
)
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
    FlowPublishIn,
    _check_skill_attachments,
    validate_definition_for_workspace,
)

__all__ = ["studio_flows_router"]


studio_flows_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])


logger = logging.getLogger(__name__)


#: One transaction carrying the session workspace's RLS context. Lives in
#: `deps` so the webhook can use it without this module; kept under its
#: old name here for the routers that import it.
_tx = workspace_tx


# -- schemas ----------------------------------------------------------------


class StudioFlowCreate(BaseModel):
    name: str
    flow_type: Literal["pipeline", "crew"] = "pipeline"
    definition: FlowDefinition
    description: str | None = None
    #: authz: file the new flow in a folder. Required of a principal
    #: holding `draft:flows` on some projects only, since an unfiled flow is
    #: visible only to workspace-wide holders.
    folder_id: str | None = None


class StudioFlowUpdate(BaseModel):
    name: str | None = None
    definition: FlowDefinition | None = None
    description: str | None = None
    # Saving a hand-edit to a `managed_by: code` flow requires an explicit
    # override — the repo is its source of truth, so the studio confirms first.
    override_managed: bool = False
    #: The draft revision this edit started from (`draft_revision_id` as
    #: last seen). Sent: a definition save is refused 409 `stale_draft` when
    #: someone else has written the draft since. Omitted: not checked.
    base_revision_id: str | None = None


class GateResultOut(BaseModel):
    """One suite's contribution to a publish gate."""

    suite_id: str
    suite_name: str
    threshold: float
    score: float | None = None
    run_status: str  # eval_runs.status: queued|running|succeeded|failed
    passed: bool | None = None  # None until the eval run finishes


class PublishStatusOut(BaseModel):
    """Detailed gate status of a flow's latest version: drives the
    editor's publish banner while a gate runs and after it passes/blocks."""

    version: int
    status: Literal["none", "pending_gate", "published", "blocked", "archived"]
    eval_score: float | None = None
    gates: list[GateResultOut] = []


class StudioFlowPage(BaseModel):
    items: list[StudioFlowSummary]
    #: Set when `limit` cut the page short; pass it back as `cursor`.
    next_cursor: str | None = None


class FlowRollupEntry(BaseModel):
    """One flow's window figures, for the `/flows` listing's stat strip,
    sparklines and "most run"/"highest spend" sorts (listing conformance)."""

    flow_id: str
    runs: int
    runs_by_day: list[int]
    last_run_at: datetime | None = None
    spend_usd: float
    failed_runs: int


class FlowRollupTotals(BaseModel):
    flows_total: int
    added_this_month: int
    runs: int
    runs_prev: int
    avg_run_ms: float | None = None
    spend_usd: float
    spend_prev: float


class FlowRollup(BaseModel):
    window_days: int
    totals: FlowRollupTotals
    items: list[FlowRollupEntry]


#: The list's select: the same columns minus the draft definition itself.
_FLOW_LIST_SELECT = _FLOW_SELECT.replace(" f.draft_definition,", "", 1)


# -- flows (draft persistence) ------------------------------------------------


async def _require_folder_target(
    conn: AsyncConnection, authz: Authz, permission: str, folder_id: str
) -> None:
    """A folder named in a body: 422 when it does not exist, then the
    permission on its project."""
    try:
        uuid.UUID(folder_id)
    except ValueError:
        raise ApiError(422, "validation_error", f"folder {folder_id} not found") from None
    exists = (
        await conn.execute(text("SELECT 1 FROM folders WHERE id = :id"), {"id": folder_id})
    ).first()
    if exists is None:
        raise ApiError(422, "validation_error", f"folder {folder_id} not found")
    require_on(authz, permission, await resolve_ref(conn, "folder", folder_id))


@studio_flows_router.post("/flows", status_code=201)
async def create_flow(
    body: StudioFlowCreate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> StudioFlowOut:
    if body.folder_id is None and not authz.wide("draft:flows"):
        raise ApiError(422, "validation_error", "Choose a folder for the new workflow")
    await validate_definition_for_workspace(
        body.definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
    )
    flow_type, task_queue = _flow_routing(body.definition)
    flow_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        if body.folder_id is not None:
            await _require_folder_target(conn, authz, "draft:flows", body.folder_id)
        await _check_skill_attachments(conn, body.definition, deps.registry)
        try:
            await conn.execute(
                text(
                    "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                    " draft_definition, description, folder_id)"
                    " VALUES (:id, :ws, :name, :flow_type, :task_queue,"
                    " CAST(:definition AS jsonb), :description, :folder_id)"
                ),
                {
                    "folder_id": body.folder_id,
                    "id": flow_id,
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "flow_type": flow_type,
                    "task_queue": task_queue,
                    "definition": json.dumps(
                        body.definition.model_dump(mode="json", by_alias=True)
                    ),
                    "description": body.description,
                },
            )
        except IntegrityError as error:
            raise ApiError(
                409,
                "conflict",
                f"a workflow named {body.name!r} already exists in this workspace",
            ) from error
        # Package sets are ensured after the definition is written, so
        # a save that fails validation never leaves a set behind.
        await sync_code_packages(conn, ctx, body.definition, deps=deps)
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    return _flow_out(row)


@studio_flows_router.get("/flows")
async def list_flows(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    folder_id: str | None = None,
    project_id: str | None = None,
    tag_id: str | None = None,
    limit: Annotated[int | None, Query(ge=1, le=500)] = None,
    cursor: str | None = None,
) -> StudioFlowPage:
    """Optionally filtered by organization: a folder, a project (any
    folder in it), or a tag. Newest-edited first.

    Rows are summaries (no draft definition; `GET /flows/{id}` has it).
    Without `limit` every flow comes back, as the pickers and the `/flows`
    hierarchy need the whole catalog. With it, a keyset page over
    `(updated_at, id)`; `next_cursor` continues it."""
    scope, params = folder_filter(authz, "read:workspace", "f.folder_id")
    where = f" WHERE f.workspace_id = :ws AND f.owner_kind IS NULL AND {scope}"  # not Ask's
    params["ws"] = ctx.workspace_id
    if folder_id is not None:
        where += " AND f.folder_id = :folder_id"
        params["folder_id"] = folder_id
    if project_id is not None:
        where += " AND f.folder_id IN (SELECT id FROM folders WHERE project_id = :project_id)"
        params["project_id"] = project_id
    if tag_id is not None:
        where += " AND EXISTS (SELECT 1 FROM flow_tags ft WHERE ft.flow_id = f.id"
        where += " AND ft.tag_id = :tag_id)"
        params["tag_id"] = tag_id
    if cursor is not None:
        params["cur_at"], params["cur_id"] = decode_cursor(cursor)
        where += " AND (f.updated_at, f.id) < (:cur_at, CAST(:cur_id AS uuid))"
    order = " ORDER BY f.updated_at DESC, f.id DESC"
    if limit is not None:
        order += " LIMIT :limit"
        params["limit"] = limit + 1  # one extra row says whether there is more
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (await conn.execute(text(f"{_FLOW_LIST_SELECT}{where}{order}"), params)).all()
    next_cursor = None
    if limit is not None and len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(rows[-1].updated_at, str(rows[-1].id))
    return StudioFlowPage(items=[_flow_summary(row) for row in rows], next_cursor=next_cursor)


# -- rollup (listing conformance) --------------------------------------------
#
# Simpler than the agents rollup: `runs.flow_id` is a direct FK column, so
# attribution is a plain `GROUP BY flow_id` — no LATERAL scan through a flow
# definition's JSON nodes, because that machinery exists only to dig agent
# references out of a *different* flow's definition, not to find a run's own
# flow.
#
# Run counts, failures, last run, per-flow spend and the sparkline read
# `flow_run_days` (migration 1795500000), a trigger-kept rollup per flow
# version and UTC day, instead of grouping raw `runs`/`usage_ledger` rows on
# every load. Windows are therefore whole UTC days, today included, as the
# sparkline's always were. Two figures stay on the raw tables: the median run
# time (a median does not roll up) and the headline spend, which for a
# workspace-wide reader includes spend no run owns (knowledge ingestion).

#: The first UTC day of a `:days`-day window that ends today.
_WINDOW_START = "((now() AT TIME ZONE 'UTC')::date - (:days - 1))"


_PREV_START = "((now() AT TIME ZONE 'UTC')::date - (:days2 - 1))"


_ROLLUP_FLOWS_TOTALS = (
    "SELECT count(*) AS flows_total,"
    " count(*) filter (where created_at >= date_trunc('month', now())) AS added_this_month"
    " FROM flows f WHERE f.workspace_id = :ws AND f.owner_kind IS NULL AND {flow_scope}"
)


_ROLLUP_FLOW_RUN_COUNTS = (
    "SELECT"
    f" COALESCE(sum(d.runs) filter (where d.day >= {_WINDOW_START}), 0) AS runs,"
    f" COALESCE(sum(d.runs) filter (where d.day < {_WINDOW_START}), 0) AS runs_prev"
    " FROM flow_run_days d"
    f" WHERE d.workspace_id = :ws AND d.day >= {_PREV_START} AND {{day_scope}}"
)


# `avg_ms` used to be a plain mean over *every* terminal
# run in the window — failed, cancelled, and any run that sat parked in a
# Wait step or on human-in-the-loop approval, whose wall-clock duration has
# nothing to do with how long the workflow's own steps took. One HiL run left
# open over lunch could single-handedly produce a 40-minute "average". Median
# of succeeded runs only: a small number of pathological outliers can't drag
# the figure, and a run that never finished can't count at all.
_ROLLUP_FLOW_MEDIAN_RUN = (
    "SELECT"
    " percentile_cont(0.5) within group ("
    "   order by extract(epoch from (completed_at - started_at)) * 1000"
    " ) filter (where status = 'succeeded' and completed_at is not null"
    "     and started_at is not null) AS avg_ms"
    " FROM runs"
    " WHERE workspace_id = :ws"
    f" AND created_at >= ({_WINDOW_START}::timestamp AT TIME ZONE 'UTC')"
    " AND {run_scope}"
)


# `:days2` (`2 * days`, bound by the caller) both drives `spend_prev` and
# bounds the outer `WHERE` so the planner can prune.
_ROLLUP_FLOW_SPEND_WINDOW_TOTALS = (
    "SELECT"
    " COALESCE(SUM(cost_usd) filter (where created_at >= now() - make_interval(days => :days)), 0)"
    "   AS spend_usd,"
    " COALESCE(SUM(cost_usd) filter (where created_at >= now() - make_interval(days => :days2)"
    "   and created_at < now() - make_interval(days => :days)), 0) AS spend_prev"
    " FROM usage_ledger"
    " WHERE workspace_id = :ws AND created_at >= now() - make_interval(days => :days2)"
    " AND {spend_scope}"
)


# One row per flow (LEFT JOIN from the full `flows` set) — a flow with no
# runs in the window still gets a row of zeros/nulls, never gets dropped.
_ROLLUP_FLOW_RUN_TOTALS = (
    "SELECT f.id AS flow_id, COALESCE(sum(d.runs), 0) AS runs, max(d.last_run_at) AS last_run_at,"
    " COALESCE(sum(d.failed_runs), 0) AS failed_runs, COALESCE(sum(d.spend_usd), 0) AS spend_usd"
    " FROM flows f"
    " LEFT JOIN flow_run_days d ON d.workspace_id = f.workspace_id AND d.flow_id = f.id"
    f"   AND d.day >= {_WINDOW_START}"
    " WHERE f.workspace_id = :ws AND f.owner_kind IS NULL AND {flow_scope}"
    " GROUP BY f.id"
    " ORDER BY f.id"
)


# Every flow x every day in the window, zero-filled — a shorter array would
# silently shift the client's sparkline.
_ROLLUP_FLOW_RUNS_BY_DAY = (
    "WITH day_series AS ("
    f"  SELECT generate_series({_WINDOW_START}, (now() AT TIME ZONE 'UTC')::date,"
    "    interval '1 day')::date AS day"
    "), run_days AS ("
    "  SELECT flow_id, day, sum(runs) AS runs FROM flow_run_days"
    f"  WHERE workspace_id = :ws AND day >= {_WINDOW_START}"
    "  GROUP BY flow_id, day"
    ")"
    " SELECT f.id AS flow_id, d.day, COALESCE(rd.runs, 0) AS runs"
    " FROM flows f"
    " CROSS JOIN day_series d"
    " LEFT JOIN run_days rd ON rd.flow_id = f.id AND rd.day = d.day"
    " WHERE f.workspace_id = :ws AND f.owner_kind IS NULL AND {flow_scope}"
    " ORDER BY f.id, d.day"
)


# Registered ahead of `/{flow_id}` below — Starlette matches routes in
# registration order, and `/{flow_id}` would otherwise swallow `/rollup` as
# flow_id="rollup" (same trap `agents_api.py` documents).
@studio_flows_router.get("/flows/rollup")
async def get_flows_rollup(
    ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep, days: int = Query(7, ge=1, le=90)
) -> FlowRollup:
    """Sums over the flows the caller can see. For a workspace-wide holder
    that is the whole workspace, spend not attributed to a run included; for a
    project member it is their projects' flows, their runs and those runs'
    spend only."""
    flow_scope, scope_params = flow_filter(authz, "read:workspace", "f.id")
    run_scope, _ = flow_filter(authz, "read:workspace", "flow_id")
    day_scope, _ = flow_filter(authz, "read:workspace", "d.flow_id")
    if run_scope == "TRUE":
        spend_scope = "TRUE"
    else:
        inner, _ = flow_filter(authz, "read:workspace", "authz_r.flow_id")
        spend_scope = f"run_id IN (SELECT authz_r.id FROM runs authz_r WHERE {inner})"
    scopes = {
        "flow_scope": flow_scope,
        "run_scope": run_scope,
        "day_scope": day_scope,
        "spend_scope": spend_scope,
    }

    def sql(template: str) -> Any:
        return text(template.format(**scopes))

    params = {"ws": ctx.workspace_id, "days": days, "days2": days * 2, **scope_params}
    async with _tx(deps, ctx.workspace_id) as conn:
        flows_totals = (await conn.execute(sql(_ROLLUP_FLOWS_TOTALS), params)).one()
        run_counts = (await conn.execute(sql(_ROLLUP_FLOW_RUN_COUNTS), params)).one()
        median = (await conn.execute(sql(_ROLLUP_FLOW_MEDIAN_RUN), params)).one()
        spend_window = (await conn.execute(sql(_ROLLUP_FLOW_SPEND_WINDOW_TOTALS), params)).one()
        run_totals = (await conn.execute(sql(_ROLLUP_FLOW_RUN_TOTALS), params)).all()
        day_rows = (await conn.execute(sql(_ROLLUP_FLOW_RUNS_BY_DAY), params)).all()

    runs_by_day: dict[str, list[int]] = {}
    for row in day_rows:
        runs_by_day.setdefault(str(row.flow_id), []).append(int(row.runs))

    return FlowRollup(
        window_days=days,
        totals=FlowRollupTotals(
            flows_total=int(flows_totals.flows_total),
            added_this_month=int(flows_totals.added_this_month),
            runs=int(run_counts.runs),
            runs_prev=int(run_counts.runs_prev),
            avg_run_ms=None if median.avg_ms is None else float(median.avg_ms),
            spend_usd=float(spend_window.spend_usd),
            spend_prev=float(spend_window.spend_prev),
        ),
        items=[
            FlowRollupEntry(
                flow_id=str(row.flow_id),
                runs=int(row.runs),
                runs_by_day=runs_by_day.get(str(row.flow_id), [0] * days),
                last_run_at=row.last_run_at,
                spend_usd=float(row.spend_usd),
                failed_runs=int(row.failed_runs),
            )
            for row in run_totals
        ],
    )


@studio_flows_router.get("/flows/{flow_id}")
async def get_flow(
    flow_id: str, ctx: WorkspaceDep, deps: DepsDep, edit_session: EditSessionDep = None
) -> StudioFlowOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        lock = await read_edit_lock(conn, flow_id)
    held = (
        lock is not None
        and edit_session is not None
        and lock.session_id == edit_session
        and lock.user_id == _session_user_id(ctx)
    )
    return _flow_out(row).model_copy(update={"edit_lock": _edit_lock_out(lock, held=held)})


class FlowOrganizationPut(BaseModel):
    """Full-set semantics: `folder_id: null` unfiles the flow and
    `tag_ids` replaces the tag set — no tri-state merge."""

    folder_id: str | None = None
    tag_ids: list[str] = []


@studio_flows_router.put("/flows/{flow_id}/organization")
async def set_flow_organization(
    flow_id: str, body: FlowOrganizationPut, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> StudioFlowOut:
    """The route gate covers the source (the flow's current project); this
    covers the destination. Unfiling needs `write:flows` workspace-wide:
    an unfiled flow has no project, so a project member would lose it."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        if body.folder_id is not None:
            # RLS: a foreign workspace's folder reads as absent (422).
            await _require_folder_target(conn, authz, "write:flows", body.folder_id)
        elif not authz.wide("write:flows"):
            raise ApiError(
                403, "forbidden", "Moving a workflow out of every project needs workspace access"
            )
        tag_ids = list(dict.fromkeys(body.tag_ids))  # de-dupe, keep order
        if tag_ids:
            known = {
                str(row.id)
                for row in await conn.execute(
                    text("SELECT id FROM tags WHERE id = ANY(CAST(:ids AS uuid[]))"),
                    {"ids": tag_ids},
                )
            }
            missing = [tag for tag in tag_ids if tag not in known]
            if missing:
                raise ApiError(422, "validation_error", "unknown tags", detail={"missing": missing})
        await conn.execute(
            text("UPDATE flows SET folder_id = :folder_id, updated_at = now() WHERE id = :id"),
            {"folder_id": body.folder_id, "id": flow_id},
        )
        await conn.execute(text("DELETE FROM flow_tags WHERE flow_id = :id"), {"id": flow_id})
        for tag_id in tag_ids:
            await conn.execute(
                text(
                    "INSERT INTO flow_tags (workspace_id, flow_id, tag_id)"
                    " VALUES (:ws, :flow_id, :tag_id)"
                ),
                {"ws": ctx.workspace_id, "flow_id": flow_id, "tag_id": tag_id},
            )
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    return _flow_out(row)


@studio_flows_router.put("/flows/{flow_id}")
async def update_flow(
    flow_id: str,
    body: StudioFlowUpdate,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    if body.definition is not None:
        await validate_definition_for_workspace(
            body.definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        if body.definition is not None:
            # One editor at a time — a tab that doesn't hold the lock is refused.
            await check_edit_lock(conn, flow_id, edit_session, _session_user_id(ctx))
            # And a save from a stale draft is refused, whoever wrote since.
            if "base_revision_id" in body.model_fields_set:
                await check_draft_base(conn, flow_id, body.base_revision_id)
            await _guard_draft_write(conn, current, body.definition, body.override_managed, deps)
        if body.name is not None:
            try:
                await conn.execute(
                    text("UPDATE flows SET name = :name, updated_at = now() WHERE id = :id"),
                    {"name": body.name, "id": flow_id},
                )
            except IntegrityError as error:
                raise ApiError(
                    409,
                    "conflict",
                    f"a workflow named {body.name!r} already exists in this workspace",
                ) from error
        if body.description is not None:
            await conn.execute(
                text(
                    "UPDATE flows SET description = :description, updated_at = now() WHERE id = :id"
                ),
                {"description": body.description, "id": flow_id},
            )
        if body.definition is not None:
            await check_flow_references(conn, authz, body.definition)
            await _write_draft(conn, ctx, deps, flow_id, body.definition, source="editor")
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    return _flow_out(row)


@studio_flows_router.delete("/flows/{flow_id}", status_code=204)
async def delete_flow(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        published = await _fetch_published_definition(conn, ctx.workspace_id, flow_id)
        digest_names = digest_names_in(published.nodes) if published is not None else []
        waiting = await waiting_digest_keys(conn, digest_names)
        # The FK cascade removes trigger rows but not Temporal Schedules —
        # deregister first (accept: deleting the flow removes them).
        await deregister_flow_triggers(
            conn, workspace_id=ctx.workspace_id, flow_id=flow_id, temporal=deps.temporal
        )
        # Digest: the flow's digests go with it, waiting items included —
        # unlike a deactivation, there is no later activation to release them.
        await delete_digest_items(conn, digest_names)
        await conn.execute(text("DELETE FROM flows WHERE id = :id"), {"id": flow_id})
    await cancel_digest_workflows(deps.temporal, ctx.workspace_id, waiting)
    return Response(status_code=204)


def _duplicate_name(original: str, taken: set[str]) -> str:
    """`"<name> (copy)"`, then `"<name> (copy 2)"`, `"(copy 3)"`… until free.
    Names are unique per workspace; a predictable free name keeps duplicate
    from 409ing and the listing readable after repeated copies."""
    candidate = f"{original} (copy)"
    if candidate not in taken:
        return candidate
    n = 2
    while f"{original} (copy {n})" in taken:
        n += 1
    return f"{original} (copy {n})"


@studio_flows_router.post("/flows/{flow_id}/duplicate", status_code=201)
async def duplicate_flow(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioFlowOut:
    """Clone a flow's **draft** into a brand-new draft flow. The copy is
    independent: a fresh id, `"<name> (copy)"`, the source's `draft_definition`
    verbatim (invariant: the stored format is copied, never transformed), and
    nothing else — `active_version_id` stays NULL, no `flow_versions` rows are
    copied, and no triggers are registered (only publish/activate register
    triggers). Editor authz + workspace-scoped 404 come from the
    matrix, same as flow update."""
    new_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        # A targeted existence/name read — the copy only needs the source name,
        # so avoid the full `_FLOW_SELECT` (draft JSONB + correlated subqueries).
        # The explicit 404 mirrors `_fetch_flow`: without it a missing/foreign
        # source would insert 0 rows and surface as a confusing later error.
        source = (
            await conn.execute(
                text("SELECT name FROM flows WHERE id = :src AND workspace_id = :ws"),
                {"src": flow_id, "ws": ctx.workspace_id},
            )
        ).first()
        if source is None:
            raise ApiError(404, "not_found", f"flow {flow_id} not found")
        taken = {
            row.name
            for row in await conn.execute(
                text("SELECT name FROM flows WHERE workspace_id = :ws"),
                {"ws": ctx.workspace_id},
            )
        }
        new_name = _duplicate_name(source.name, taken)
        # INSERT … SELECT copies draft_definition/flow_type/task_queue/folder_id
        # straight from the source row: the draft is duplicated byte-for-byte and
        # never revalidated or reshaped, and the copy lands in the same folder as
        # its source. active_version_id / is_active keep their column defaults
        # (NULL / false) — the copy is a pristine draft.
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " folder_id, draft_definition, description)"
                " SELECT :new_id, workspace_id, :name, flow_type, task_queue,"
                " folder_id, draft_definition, description"
                " FROM flows WHERE id = :src AND workspace_id = :ws"
            ),
            {"new_id": new_id, "name": new_name, "src": flow_id, "ws": ctx.workspace_id},
        )
        await record_audit(
            conn,
            ctx,
            action="flow.duplicate",
            target_type="flow",
            target_id=new_id,
            metadata={"source_flow_id": flow_id},
        )
        row = await _fetch_flow(conn, ctx.workspace_id, new_id)
    return _flow_out(row)


# -- publish + activation lifecycle --------------------------------


@studio_flows_router.post("/flows/{flow_id}/publish")
async def publish_flow(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    body: Annotated[FlowPublishIn | None, Body()] = None,
) -> StudioFlowOut:
    """Copy the draft into an immutable `flow_versions` row. Promotion
    gate: with no gate-attached suites the version activates inline
    (moves `active_version_id`, re-registers an active flow's triggers). With
    gates, the candidate lands **un-activated** (`pending_gate`) and the
    tamtree-system `PromotionWorkflow` runs one `EvalRunWorkflow` per suite in
    simulate mode — it activates the version only when every suite scores
    `>= threshold`, else leaves it `blocked`. Poll `GET …/publish-status`.
    The staging core is shared with rollback and `/v1`
    (`publishing.py`)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        staged = await stage_publish(
            conn,
            ctx=ctx,
            db=deps.db,
            registry=deps.registry,
            temporal=deps.temporal,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            published_by=_session_user_id(ctx),
            note=body.note if body else None,
            authz=authz,
        )
        # Minimum event set: publish is auditable.
        await record_audit(
            conn,
            ctx,
            action="flow.publish",
            target_type="flow",
            target_id=flow_id,
            metadata={"version": staged.version, "gated": staged.status == "pending_gate"},
        )
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    await dispatch_promotion(deps.temporal_system, staged)
    return _flow_out(row)


@studio_flows_router.post("/flows/{flow_id}/activate")
async def activate_flow(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioFlowOut:
    """Turn the published version's triggers on. Draft-only flows cannot
    activate — publish first (triggers always execute the published
    version). Idempotent: re-activating re-converges the registrations."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        definition = await _fetch_published_definition(conn, ctx.workspace_id, flow_id)
        if definition is None:
            raise ApiError(
                409, "conflict", f"flow {flow_id} has no published version; publish it first"
            )
        await conn.execute(
            text("UPDATE flows SET is_active = true, updated_at = now() WHERE id = :id"),
            {"id": flow_id},
        )
        await register_flow_triggers(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            definition=definition,
            temporal=deps.temporal,
        )
        waiting = await waiting_digest_keys(conn, digest_names_in(definition.nodes))
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    # Items that waited while the flow was off are released by the usual
    # rule from now. After the commit, so the workflows find the digest active.
    await resume_digest_workflows(deps.temporal, ctx.workspace_id, waiting)
    return _flow_out(row)


@studio_flows_router.post("/flows/{flow_id}/deactivate")
async def deactivate_flow(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioFlowOut:
    """Turn triggers off and drop their registrations. Idempotent.

    Digest: a digest's waiting items are kept, and released on the next
    activation; only the workflows waiting on them stop."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        digest_names = await _registered_digest_names(conn, flow_id)
        await conn.execute(
            text("UPDATE flows SET is_active = false, updated_at = now() WHERE id = :id"),
            {"id": flow_id},
        )
        await deregister_flow_triggers(
            conn, workspace_id=ctx.workspace_id, flow_id=flow_id, temporal=deps.temporal
        )
        waiting = await waiting_digest_keys(conn, digest_names)
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    await cancel_digest_workflows(deps.temporal, ctx.workspace_id, waiting)
    return _flow_out(row)


async def _registered_digest_names(conn: AsyncConnection, flow_id: str) -> list[str]:
    rows = (
        await conn.execute(
            text(
                "SELECT config->>'digest_name' AS name FROM triggers"
                " WHERE flow_id = :fid AND type = 'digest'"
            ),
            {"fid": flow_id},
        )
    ).all()
    return [str(row.name) for row in rows if row.name]


# -- promotion gates ---------------------------------------------------


def _gate_passed(run_status: str, score: float | None, threshold: float) -> bool | None:
    """A gate's verdict from its eval run: None while the run is still queued
    or running; True/False once it reaches a terminal state (fail-closed)."""
    if run_status not in ("succeeded", "failed"):
        return None
    return run_status == "succeeded" and score is not None and score >= threshold


@studio_flows_router.get("/flows/{flow_id}/publish-status")
async def get_publish_status(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> PublishStatusOut:
    """The latest version's promotion state plus the per-suite gate breakdown.
    The editor polls this after publish while `status` is
    `pending_gate` and renders the result once it settles."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        version = (
            await conn.execute(
                text(
                    "SELECT version, status, eval_score FROM flow_versions"
                    " WHERE flow_id = :fid ORDER BY version DESC LIMIT 1"
                ),
                {"fid": flow_id},
            )
        ).first()
        if version is None:
            return PublishStatusOut(version=0, status="none", eval_score=None, gates=[])
        gate_rows = (
            await conn.execute(
                text(
                    "SELECT er.suite_id, s.name AS suite_name, er.status AS run_status,"
                    " er.score, COALESCE(g.threshold, 0.9) AS threshold"
                    " FROM eval_runs er JOIN eval_suites s ON s.id = er.suite_id"
                    " LEFT JOIN promotion_gates g"
                    "   ON g.suite_id = er.suite_id AND g.flow_id = er.flow_id"
                    " WHERE er.flow_id = :fid AND er.flow_version = :ver"
                    " ORDER BY s.name"
                ),
                {"fid": flow_id, "ver": version.version},
            )
        ).all()
    gates = [
        GateResultOut(
            suite_id=str(row.suite_id),
            suite_name=row.suite_name,
            threshold=float(row.threshold),
            score=float(row.score) if row.score is not None else None,
            run_status=row.run_status,
            passed=_gate_passed(
                row.run_status,
                float(row.score) if row.score is not None else None,
                float(row.threshold),
            ),
        )
        for row in gate_rows
    ]
    return PublishStatusOut(
        version=int(version.version),
        status=version.status,
        eval_score=float(version.eval_score) if version.eval_score is not None else None,
        gates=gates,
    )

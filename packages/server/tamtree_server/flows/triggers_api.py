"""Studio flow surface: a flow's triggers, trigger digests, schedule preview and poll samples."""

import asyncio
import contextlib
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import (
    TQ_IO,
    PollSampleInput,
    PollSampleOutcome,
    PollSampleWorkflow,
)
from tamtree_engine.digest import digest_settings_from_config, release_due_at
from tamtree_kernel import FlowDefinition
from tamtree_kernel.ids import uuid7

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.authz import (
    AuthzDep,
    folder_filter,
)
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.flows.studio_shared import _STEP_TEST_TIMEOUT, _check_code_run_rate, _fetch_flow
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.plugins.declarative import declarative_trigger_specs_on
from tamtree_server.runs.digests import (
    active_digests,
    release_digest_now,
    waiting_digest_keys,
)
from tamtree_server.runs.triggers import (
    TRIGGER_NODE_KINDS,
    preview_schedule_times,
    trigger_config_payload,
)
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
    check_budget,
)

triggers_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

_tx = workspace_tx


class TriggerHealthOut(BaseModel):
    """One registered trigger's health: how its last fire went,
    how many it has had, and — for the time-based kinds — when the next one is
    due. `last_sample` is the first item of the last successful fire; it also
    feeds the data pills, so node-1 can offer real fields.

    `next_fire_at` is None whenever Temporal cannot be asked: the health
    surface degrades to "not known", never to an error."""

    trigger_id: str
    kind: str
    node_id: str | None = None
    enabled: bool
    last_fire_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None
    fired_count: int = 0
    filtered_count: int = 0
    next_fire_at: datetime | None = None
    last_sample: Any | None = None


class TriggerHealthPage(BaseModel):
    items: list[TriggerHealthOut] = []


class TriggerAttentionOut(BaseModel):
    """One enabled trigger currently in error, named by its flow — the payload
    for the workspace-level "needs attention" surface (Runs page). Carries the
    flow name and the already-sanitized `last_error` so an owner learns a
    workflow stopped triggering without opening each flow's editor."""

    trigger_id: str
    flow_id: str
    flow_name: str
    kind: str
    node_id: str | None = None
    last_fire_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None


class TriggerAttentionPage(BaseModel):
    items: list[TriggerAttentionOut] = []


@triggers_router.get("/flows/{flow_id}/triggers")
async def list_trigger_health(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> TriggerHealthPage:
    """This flow's registered triggers and their health — the
    editor's status dots and "Trigger activity" panel poll it.

    Only *registered* triggers appear: a trigger node exists in the definition
    from the moment it is drawn, but has no health until activation registers
    it, and that difference is exactly what the editor needs to show.

    Workspace-scoped by RLS like every studio read. `next_fire_at` is
    asked of Temporal per schedule and suppressed on failure — a Temporal
    outage degrades the answer to nulls, it never 500s the editor.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT t.id, t.type, t.enabled, t.config, t.temporal_schedule_id,"
                    " ts.last_fire_at, ts.last_status, ts.last_error, ts.fired_count,"
                    " ts.filtered_count, ts.last_sample"
                    " FROM triggers t LEFT JOIN trigger_state ts ON ts.trigger_id = t.id"
                    " WHERE t.flow_id = :fid ORDER BY t.type, t.id"
                ),
                {"fid": flow_id},
            )
        ).all()
    # One Temporal round-trip per schedule, in parallel: the editor polls this
    # every 30 s, and K serial describes would stack K network RTTs onto it.
    next_fires = await asyncio.gather(
        *(_next_fire_at(deps, row.temporal_schedule_id) for row in rows)
    )
    items = []
    for row, next_fire_at in zip(rows, next_fires, strict=True):
        config = row.config or {}
        node_id = config.get("node_id")
        items.append(
            TriggerHealthOut(
                trigger_id=str(row.id),
                kind=str(row.type),
                node_id=str(node_id) if node_id else None,
                enabled=bool(row.enabled),
                last_fire_at=row.last_fire_at,
                last_status=row.last_status,
                last_error=row.last_error,
                fired_count=int(row.fired_count or 0),
                filtered_count=int(row.filtered_count or 0),
                next_fire_at=next_fire_at,
                last_sample=row.last_sample,
            )
        )
    return TriggerHealthPage(items=items)


@triggers_router.get("/triggers/attention")
async def list_trigger_attention(
    ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> TriggerAttentionPage:
    """Workspace-wide "needs attention": every *enabled* trigger whose last fire
    errored, across all flows (RLS-scoped) — powers the Runs page banner so
    an owner discovers a workflow has stopped triggering without opening each
    editor. A failing trigger creates no run, so it is invisible in the run list
    itself; this is the same sanitized `trigger_state` health, lifted to the
    workspace. `last_error` is already scrubbed of URLs/secrets and is
    shown verbatim. Newest failure first; no Temporal round-trip (unlike the
    per-flow health) — a banner never needs `next_fire_at`."""
    scope, params = folder_filter(authz, "read:runs", "f.folder_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT t.id, t.type, t.flow_id, f.name AS flow_name, t.config,"
                    " ts.last_fire_at, ts.last_status, ts.last_error"
                    " FROM triggers t JOIN flows f ON f.id = t.flow_id"
                    " JOIN trigger_state ts ON ts.trigger_id = t.id"
                    f" WHERE t.enabled AND ts.last_status = 'error' AND {scope}"
                    " ORDER BY ts.last_fire_at DESC NULLS LAST"
                ),
                params,
            )
        ).all()
    items = []
    for row in rows:
        node_id = (row.config or {}).get("node_id")
        items.append(
            TriggerAttentionOut(
                trigger_id=str(row.id),
                flow_id=str(row.flow_id),
                flow_name=str(row.flow_name),
                kind=str(row.type),
                node_id=str(node_id) if node_id else None,
                last_fire_at=row.last_fire_at,
                last_status=row.last_status,
                last_error=row.last_error,
            )
        )
    return TriggerAttentionPage(items=items)


class DigestKeyOut(BaseModel):
    """One key waiting in a digest. `key` is shown as given (it can be
    personal data, and it is deleted with the rows); `key_hash` is what
    *Release now* names."""

    key: str
    key_hash: str
    count: int
    first_at: datetime
    last_at: datetime
    release_at: datetime


class DigestWaitingOut(BaseModel):
    """A Digest Trigger's panel: what is waiting and when it goes."""

    trigger_id: str
    digest_name: str
    waiting_items: int
    keys: list[DigestKeyOut] = []


class DigestReleaseIn(BaseModel):
    """*Release now*: one key, or every waiting key when `key_hash` is None."""

    key_hash: str | None = None


class DigestReleaseOut(BaseModel):
    """How many keys were told to release."""

    keys: int


class DigestOptionOut(BaseModel):
    digest_name: str
    flow_id: str
    flow_name: str


class DigestOptionPage(BaseModel):
    items: list[DigestOptionOut] = []


async def _digest_trigger(conn: AsyncConnection, trigger_id: str) -> Any:
    row = (
        await conn.execute(
            text(
                "SELECT id, config FROM triggers WHERE id = CAST(:id AS uuid) AND type = 'digest'"
            ),
            {"id": trigger_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"digest trigger {trigger_id} not found")
    return row


@triggers_router.get("/triggers/{trigger_id}/digest")
async def get_digest_waiting(trigger_id: str, ctx: WorkspaceDep, deps: DepsDep) -> DigestWaitingOut:
    """The digest's waiting keys — count, first and last item, and when
    the release rule says each goes. The editor's trigger panel polls it, and
    the deactivate dialog reads `waiting_items` for "N items are waiting"."""
    async with _tx(deps, ctx.workspace_id) as conn:
        trigger = await _digest_trigger(conn, trigger_id)
        config = dict(trigger.config or {})
        name = str(config.get("digest_name") or "")
        rows = await waiting_digest_keys(conn, [name])
    settings = digest_settings_from_config(config, flow_id="", trigger_id=str(trigger.id))
    keys = [
        DigestKeyOut(
            key=str(row.key),
            key_hash=str(row.key_hash),
            count=int(row.count),
            first_at=row.first_at,
            last_at=row.last_at,
            release_at=(
                row.last_at
                if int(row.count) >= settings.max_items
                else release_due_at(first_at=row.first_at, last_at=row.last_at, settings=settings)
            ),
        )
        for row in rows
    ]
    return DigestWaitingOut(
        trigger_id=str(trigger.id),
        digest_name=name,
        waiting_items=sum(key.count for key in keys),
        keys=keys,
    )


@triggers_router.post("/triggers/{trigger_id}/digest/release", status_code=202)
async def release_digest(
    trigger_id: str, body: DigestReleaseIn, ctx: WorkspaceDep, deps: DepsDep
) -> DigestReleaseOut:
    """*Release now*: signal `release_now` to one key's workflow, or to
    every waiting key's. The release itself is the workflow's, so this answers
    202 and the panel's next poll shows the count going down."""
    if deps.temporal is None:
        raise ApiError(503, "unavailable", "the workflow engine is unavailable — try again")
    async with _tx(deps, ctx.workspace_id) as conn:
        trigger = await _digest_trigger(conn, trigger_id)
        name = str((trigger.config or {}).get("digest_name") or "")
        rows = await waiting_digest_keys(conn, [name])
        hashes = [str(row.key_hash) for row in rows]
        if body.key_hash is not None:
            if body.key_hash not in hashes:
                raise ApiError(404, "not_found", "nothing is waiting under that key")
            hashes = [body.key_hash]
        # Releasing starts runs on the author's say-so, ahead of the rule they
        # set — an editor action worth a row, like activating the flow.
        await record_audit(
            conn,
            ctx,
            action="digest.release",
            target_type="trigger",
            target_id=trigger_id,
            metadata={"digest": name, "keys": len(hashes)},
        )
    await release_digest_now(deps.temporal, ctx.workspace_id, name, hashes)
    return DigestReleaseOut(keys=len(hashes))


@triggers_router.get("/digests")
async def list_digests(ctx: WorkspaceDep, deps: DepsDep) -> DigestOptionPage:
    """The workspace's active digests, for the Add to Digest picker."""
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = await active_digests(conn)
    return DigestOptionPage(
        items=[
            DigestOptionOut(
                digest_name=str(row.digest_name),
                flow_id=str(row.flow_id),
                flow_name=str(row.flow_name),
            )
            for row in rows
        ]
    )


async def _next_fire_at(deps: DepsDep, schedule_id: Any) -> datetime | None:
    """When the Schedule behind a time-based trigger fires next, or None for
    the kinds that have no Schedule (webhook) and whenever Temporal cannot
    answer."""
    if not schedule_id or deps.temporal is None:
        return None
    with contextlib.suppress(Exception):
        description = await deps.temporal.get_schedule_handle(str(schedule_id)).describe()
        upcoming = description.info.next_action_times
        if upcoming:
            return upcoming[0]
    return None


# -- Schedule preview ----------------------------------------


class SchedulePreviewIn(BaseModel):
    """The schedule trigger's cron and timezone as they are on screen — the
    draft's, unsaved edits included."""

    cron: str = Field(max_length=200)
    timezone: str | None = Field(default=None, max_length=64)


class SchedulePreviewOut(BaseModel):
    #: The next fire times, UTC, soonest first. Nominal: jitter not applied.
    next_runs: list[datetime]
    timezone: str


@triggers_router.post("/flows/{flow_id}/schedule-preview")
async def preview_flow_schedule(
    flow_id: str, body: SchedulePreviewIn, ctx: WorkspaceDep, deps: DepsDep
) -> SchedulePreviewOut:
    """ "Next runs" for a schedule trigger, before anything is activated: the
    times Temporal itself would fire this cron in this timezone. Nothing fires
    and nothing is saved. 422 `invalid_cron` with Temporal's own reason."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
    times = await preview_schedule_times(deps.temporal, cron=body.cron, timezone=body.timezone)
    return SchedulePreviewOut(next_runs=times, timezone=body.timezone or "UTC")


# -- Poll sample ----------------------------------------------


class PollSampleOut(BaseModel):
    """What "Fetch sample now" found at the trigger's source, on the draft."""

    #: The items that passed the trigger's filter, at most 20.
    items: list[dict[str, Any]]
    #: What one run would start with: all of `items` in batch mode, the first
    #: in per-item mode. This is what "Use as test data" keeps.
    run_items: list[dict[str, Any]]
    #: How many items the response held, before the filter and the cap.
    total: int
    filtered_count: int = 0
    filter_error: str | None = None
    #: The fetch failed: the sanitized message a live fire would record.
    error: str | None = None


@triggers_router.post("/flows/{flow_id}/steps/{node_id}/poll-sample")
async def sample_poll_trigger(
    flow_id: str, node_id: str, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> PollSampleOut:
    """ "Fetch sample now": fetch a polling trigger's source once, on the
    worker, from the **saved** draft, and say what came back. Nothing is
    published or registered, no run starts, and the trigger's dedupe state is
    never read or written (`PipelineActivities.sample_poll`), so a live
    trigger still fires on an item a sample has shown. The saved draft rather
    than the screen: the fetch resolves the node's credentials, and those are
    bound to what the draft stores. Editor role (the matrix), budget and the
    step-test rate, like any author-pressed outbound request."""
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        if not flow.draft_definition:
            raise ApiError(409, "conflict", f"flow {flow_id} has no draft definition")
        definition = FlowDefinition.model_validate(flow.draft_definition)
        node = next((n for n in definition.nodes if n.id == node_id), None)
        if node is None:
            raise ApiError(404, "not_found", f"step {node_id!r} is not in this workflow")
        spec = (await declarative_trigger_specs_on(conn, ctx.workspace_id)).get(node.type)
        if spec is None and TRIGGER_NODE_KINDS.get(node.type) != "polling":
            raise ApiError(422, "validation_error", f"step {node_id!r} is not a polling trigger")
        await check_budget(conn, ctx.workspace_id)
    await _check_code_run_rate(request, ctx.workspace_id, bucket="pollsample")
    outcome: PollSampleOutcome = await deps.temporal.execute_workflow(
        PollSampleWorkflow.run,
        PollSampleInput(
            workspace_id=ctx.workspace_id,
            config=trigger_config_payload(node, kind="polling", spec=spec),
        ),
        id=f"poll-sample-{uuid7()}",
        task_queue=TQ_IO,
        execution_timeout=_STEP_TEST_TIMEOUT,
    )
    return PollSampleOut.model_validate(outcome.model_dump())

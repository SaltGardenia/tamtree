"""Studio flow surface: published versions (list, detail, delete, rollback, restore), agent drift
and promotion gates.
"""

import json
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from tamtree_kernel import FlowDefinition

from tamtree_server.agents.crew_member_agents import materialize_blank_members
from tamtree_server.agents.pins import agent_pins, strip_agent_pins
from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.authz import (
    AuthzDep,
)
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.flows.draft_history import record_draft_revision
from tamtree_server.flows.edit_lock import (
    check_edit_lock,
)
from tamtree_server.flows.publishing import dispatch_promotion, stage_publish
from tamtree_server.flows.studio_shared import (
    DraftRestoreIn,
    EditSessionDep,
    StudioFlowOut,
    _fetch_flow,
    _fetch_published_definition,
    _flow_out,
    _restore_draft,
    _session_user_id,
)
from tamtree_server.flows.version_cleanup import apply_version_cleanup, plan_version_cleanup
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.runs.cascade import RunsDeleted, reclaim_run_objects
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
)

versions_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

_tx = workspace_tx


class PromotionGateIn(BaseModel):
    threshold: float = 0.9


class PromotionGateOut(BaseModel):
    suite_id: str
    suite_name: str
    threshold: float


class PromotionGatePage(BaseModel):
    items: list[PromotionGateOut]


class FlowVersionOut(BaseModel):
    """One immutable `flow_versions` row, as the version-history view sees it.
    `active` marks the row `flows.active_version_id` points at."""

    version: int
    status: Literal["pending_gate", "published", "blocked", "archived"]
    eval_score: float | None = None
    published_by: str | None = None
    published_by_name: str | None = None  # resolved from users
    published_at: datetime
    created_at: datetime
    active: bool
    #: The publisher's "What changed?", when they said.
    note: str | None = None


class FlowVersionDetailOut(FlowVersionOut):
    """A single version plus its frozen definition (drives the diff view)."""

    definition: FlowDefinition


class FlowVersionPage(BaseModel):
    items: list[FlowVersionOut]
    #: only when the request pages (`limit`): the live
    #: version and the newest one, whatever the filter, so the two rows an
    #: author looks for first never scroll away. They are left out of `items`.
    pinned: list[FlowVersionOut] = Field(default_factory=list)
    #: The `before` that fetches the next, older page; `None` on the last one.
    next_before: int | None = None


@versions_router.get("/flows/{flow_id}/gates")
async def list_gates(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> PromotionGatePage:
    """The eval suites attached to this flow as publish gates."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT g.suite_id, s.name AS suite_name, g.threshold"
                    " FROM promotion_gates g JOIN eval_suites s ON s.id = g.suite_id"
                    " WHERE g.flow_id = :fid ORDER BY s.name"
                ),
                {"fid": flow_id},
            )
        ).all()
    return PromotionGatePage(
        items=[
            PromotionGateOut(
                suite_id=str(row.suite_id),
                suite_name=row.suite_name,
                threshold=float(row.threshold),
            )
            for row in rows
        ]
    )


@versions_router.put("/flows/{flow_id}/gates/{suite_id}")
async def upsert_gate(
    flow_id: str, suite_id: str, body: PromotionGateIn, ctx: WorkspaceDep, deps: DepsDep
) -> PromotionGateOut:
    """Attach an eval suite as a publish gate (or update its threshold).
    Publishing then blocks unless the suite scores `>= threshold`."""
    if not 0.0 <= body.threshold <= 1.0:
        raise ApiError(422, "validation_error", "threshold must be between 0 and 1")
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        suite = (
            await conn.execute(
                text("SELECT name, flow_id FROM eval_suites WHERE id = :id"), {"id": suite_id}
            )
        ).first()
        if suite is None:
            raise ApiError(404, "not_found", f"eval suite {suite_id} not found")
        # A suite that belongs to a flow gates that
        # flow only. A shared suite (no flow) may gate any flow.
        if suite.flow_id is not None and str(suite.flow_id) != flow_id:
            raise ApiError(422, "validation_error", "This test suite belongs to another workflow")
        await conn.execute(
            text(
                "INSERT INTO promotion_gates (workspace_id, flow_id, suite_id, threshold)"
                " VALUES (:ws, :flow_id, :suite_id, :threshold)"
                " ON CONFLICT (flow_id, suite_id)"
                " DO UPDATE SET threshold = EXCLUDED.threshold"
            ),
            {
                "ws": ctx.workspace_id,
                "flow_id": flow_id,
                "suite_id": suite_id,
                "threshold": body.threshold,
            },
        )
    return PromotionGateOut(suite_id=suite_id, suite_name=suite.name, threshold=body.threshold)


@versions_router.delete("/flows/{flow_id}/gates/{suite_id}", status_code=204)
async def remove_gate(flow_id: str, suite_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Detach an eval suite from this flow's publish gate. Idempotent."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        await conn.execute(
            text("DELETE FROM promotion_gates WHERE flow_id = :flow_id AND suite_id = :suite_id"),
            {"flow_id": flow_id, "suite_id": suite_id},
        )
    return Response(status_code=204)


# -- version history + rollback ----------------------------------------


_VERSION_COLUMNS = (
    "v.version, v.status, v.eval_score, v.published_by, v.published_at,"
    " v.created_at, (v.id = f.active_version_id) AS active, v.note,"
    " u.display_name AS published_by_name"
)


_VERSION_FROM = (
    " FROM flow_versions v JOIN flows f ON f.id = v.flow_id"
    " LEFT JOIN users u ON u.id = v.published_by"
    " WHERE v.flow_id = :fid AND f.workspace_id = :ws"
)


def _version_out(row: Any) -> FlowVersionOut:
    return FlowVersionOut(
        version=row.version,
        status=row.status,
        eval_score=float(row.eval_score) if row.eval_score is not None else None,
        published_by=str(row.published_by) if row.published_by is not None else None,
        published_by_name=row.published_by_name,
        published_at=row.published_at,
        created_at=row.created_at,
        active=bool(row.active),
        note=row.note,
    )


#: The history's filter, in the words the dialog uses.
#: "Published" counts archived versions, which passed their gate once.
_VERSION_FILTERS: dict[str, str] = {
    "all": "",
    "published": " AND v.status IN ('published', 'archived')",
    "gate_failed": " AND v.status = 'blocked'",
}


@versions_router.get("/flows/{flow_id}/versions")
async def list_flow_versions(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    status: Literal["all", "published", "gate_failed"] = "all",
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> FlowVersionPage:
    """The flow's immutable version history, newest first.

    `status` filters, and `limit` pages (keyset on the
    version number: `before` = the last page's `next_before`). A paged request
    also gets `pinned`, the live and the newest version regardless of the
    filter, and those two are not repeated in `items`. Without `limit` the
    answer is every version, as before, for the pickers that need them all."""
    where = _VERSION_FILTERS[status]
    params: dict[str, Any] = {"fid": flow_id, "ws": ctx.workspace_id}
    pinned: list[FlowVersionOut] = []
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        if limit is not None:
            pinned_rows = (
                await conn.execute(
                    text(
                        f"SELECT {_VERSION_COLUMNS}{_VERSION_FROM}"
                        " AND (v.id = f.active_version_id OR v.version ="
                        " (SELECT max(version) FROM flow_versions WHERE flow_id = :fid))"
                        " ORDER BY v.version DESC"
                    ),
                    params,
                )
            ).all()
            pinned = [_version_out(row) for row in pinned_rows]
            if pinned:
                where += " AND v.version <> ALL(:pinned)"
                params["pinned"] = [version.version for version in pinned]
        if before is not None:
            where += " AND v.version < :before"
            params["before"] = before
        page = f" LIMIT {limit + 1}" if limit is not None else ""
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_VERSION_COLUMNS}{_VERSION_FROM}{where} ORDER BY v.version DESC{page}"
                ),
                params,
            )
        ).all()
    more = limit is not None and len(rows) > limit
    items = [_version_out(row) for row in (rows[:limit] if limit is not None else rows)]
    return FlowVersionPage(
        items=items,
        pinned=pinned,
        next_before=items[-1].version if more and items else None,
    )


@versions_router.get("/flows/{flow_id}/versions/{version}")
async def get_flow_version(
    flow_id: str, version: int, ctx: WorkspaceDep, deps: DepsDep
) -> FlowVersionDetailOut:
    """One version with its frozen definition — the diff view's data source."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        row = (
            await conn.execute(
                text(
                    f"SELECT v.definition, {_VERSION_COLUMNS}{_VERSION_FROM} AND v.version = :ver"
                ),
                {"fid": flow_id, "ws": ctx.workspace_id, "ver": version},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no version {version}")
    base = _version_out(row)
    return FlowVersionDetailOut(
        **base.model_dump(), definition=FlowDefinition.model_validate(row.definition)
    )


class AgentDriftOut(BaseModel):
    """One agent the live version pinned that has moved on since."""

    #: Where it is named: a node id, or `node#members[i]` for a member.
    place: str
    node_id: str
    member_index: int | None
    agent_id: str
    agent_name: str
    #: The agent version the live flow version runs.
    pinned_version: int
    #: The agent's version now — what the next Publish pins.
    current_version: int


class AgentDriftListOut(BaseModel):
    items: list[AgentDriftOut]


@versions_router.get("/flows/{flow_id}/agent-drift")
async def get_agent_drift(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> AgentDriftListOut:
    """The agents the live version pinned that have a newer active
    version. Publishing picks them up; until then the live flow runs the pinned
    ones. Empty for a flow with no live version, or one published before pins."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        live = await _fetch_published_definition(conn, ctx.workspace_id, flow_id)
        if live is None:
            return AgentDriftListOut(items=[])
        pins = agent_pins(live.model_dump(mode="json", by_alias=True))
        if not pins:
            return AgentDriftListOut(items=[])
        rows = await conn.execute(
            text(
                "SELECT a.id, a.name, av.version AS current_version,"
                " pv.id AS pinned_id, pv.version AS pinned_version"
                " FROM agents a"
                " JOIN agent_versions av ON av.id = a.active_version_id"
                " JOIN agent_versions pv ON pv.agent_id = a.id"
                " WHERE a.workspace_id = :ws AND pv.id = ANY(CAST(:pins AS uuid[]))"
            ),
            {
                "ws": ctx.workspace_id,
                "pins": sorted({version for _, version in pins.values() if _is_uuid(version)}),
            },
        )
        found = {(str(row.id), str(row.pinned_id)): row for row in rows}
    items: list[AgentDriftOut] = []
    for place, (agent_id, version_id) in sorted(pins.items()):
        row = found.get((agent_id, version_id))
        if row is None or row.current_version == row.pinned_version:
            continue
        node_id, _, member = place.partition("#members[")
        items.append(
            AgentDriftOut(
                place=place,
                node_id=node_id,
                member_index=int(member.rstrip("]")) if member else None,
                agent_id=agent_id,
                agent_name=row.name,
                pinned_version=row.pinned_version,
                current_version=row.current_version,
            )
        )
    return AgentDriftListOut(items=items)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


class VersionDeleteIn(BaseModel):
    """Which versions to delete, with their runs."""

    versions: list[int] = Field(min_length=1, max_length=500)
    #: Say what would go and what stays, and delete nothing — the numbers the
    #: editor's confirm shows.
    preview: bool = False


class VersionRefusalOut(BaseModel):
    version: int
    #: Why it stays, as a sentence: "it is live".
    reason: str


class VersionDeleteOut(BaseModel):
    #: Deleted — or, on a preview, what would be.
    deleted: list[int]
    refused: list[VersionRefusalOut]
    #: The runs those versions made, which go with them.
    runs: int
    first_run_at: datetime | None = None
    last_run_at: datetime | None = None
    #: Finished eval and gate runs on those versions, which go too.
    eval_runs: int = 0
    preview: bool = False


@versions_router.post("/flows/{flow_id}/versions/delete")
async def delete_flow_versions(
    flow_id: str, body: VersionDeleteIn, ctx: WorkspaceDep, deps: DepsDep
) -> VersionDeleteOut:
    """Delete versions **and every run they made** —
    `version_cleanup` has the refusal rules, `run_cascade` the cascade
    (privacy erase's). Each version is judged on its own: the refused ones say
    why, the rest are deleted. Version numbers are never reused. Audited by the
    handler as `flow.versions_delete`, with the versions and the run count.
    `preview` answers the same question and deletes nothing."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        # Serialize with publish and rollback (the same lock): the newest
        # version can't change between judging and deleting.
        await conn.execute(text("SELECT id FROM flows WHERE id = :id FOR UPDATE"), {"id": flow_id})
        plan = await plan_version_cleanup(conn, flow_id=flow_id, versions=body.versions)
        deleted = RunsDeleted()
        if not body.preview and plan.deletable:
            deleted = await apply_version_cleanup(conn, flow_id=flow_id, plan=plan)
            await record_audit(
                conn,
                ctx,
                action="flow.versions_delete",
                target_type="flow",
                target_id=flow_id,
                metadata={
                    "versions": plan.deletable,
                    "runs": deleted.runs,
                    "eval_runs": plan.eval_runs,
                    "refused": {str(version): why for version, why in plan.refused.items()},
                },
            )
    if deleted.runs or deleted.asset_storage_keys:
        await reclaim_run_objects(
            deps.object_store, ctx.workspace_id, plan.run_ids, deleted.asset_storage_keys
        )
    return VersionDeleteOut(
        deleted=plan.deletable,
        refused=[
            VersionRefusalOut(version=version, reason=why) for version, why in plan.refused.items()
        ],
        runs=len(plan.run_ids),
        first_run_at=plan.first_run_at,
        last_run_at=plan.last_run_at,
        eval_runs=plan.eval_runs,
        preview=body.preview,
    )


@versions_router.post("/flows/{flow_id}/versions/{version}/rollback")
async def rollback_flow_version(
    flow_id: str,
    version: int,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    """Roll back = **republish an older version through the gate**:
    copy the target version's definition into the draft and stage a *new*
    candidate version via the shared publish core — the promotion gate
    applies exactly as on publish, and the old row itself never mutates. Only
    a `published` (gate-passed), non-active version is a valid target."""
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        target = (
            await conn.execute(
                text(
                    "SELECT v.id, v.status, v.definition, (v.id = f.active_version_id) AS active"
                    " FROM flow_versions v JOIN flows f ON f.id = v.flow_id"
                    " WHERE v.flow_id = :fid AND v.version = :ver"
                ),
                {"fid": flow_id, "ver": version},
            )
        ).first()
        if target is None:
            raise ApiError(404, "not_found", f"flow {flow_id} has no version {version}")
        if target.active:
            raise ApiError(409, "conflict", f"version {version} is already live")
        if target.status != "published":
            raise ApiError(
                409,
                "conflict",
                f"version {version} never passed its gate; only published versions"
                " can be rolled back to",
            )
        # A rollback rewrites the draft, so it is the lock holder's to make.
        await check_edit_lock(conn, flow_id, edit_session, _session_user_id(ctx))
        # The draft never holds agent pins; the republished version
        # keeps the target's, so it runs the agent versions it ran before.
        target_definition = FlowDefinition.model_validate(target.definition)
        draft = strip_agent_pins(target_definition).model_dump(mode="json", by_alias=True)
        # A version from before comes back with its blank members
        # made agents, so it passes the publish gate like the draft would.
        await materialize_blank_members(conn, ctx.workspace_id, draft, flow.name)
        await record_draft_revision(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            definition=draft,
            source="rollback",
            author_id=_session_user_id(ctx),
        )
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
                " updated_at = now() WHERE id = :id"
            ),
            {"definition": json.dumps(draft), "id": flow_id},
        )
        staged = await stage_publish(
            conn,
            ctx=ctx,
            db=deps.db,
            registry=deps.registry,
            temporal=deps.temporal,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            published_by=_session_user_id(ctx),
            keep_agent_pins_from=target_definition,
            authz=authz,
        )
        # Minimum event set: rollback is auditable.
        await record_audit(
            conn,
            ctx,
            action="flow.rollback",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "target_version": version,
                "staged_version": staged.version,
                "gated": staged.status == "pending_gate",
            },
        )
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    await dispatch_promotion(deps.temporal_system, staged)
    return _flow_out(row)


@versions_router.post("/flows/{flow_id}/versions/{version}/restore")
async def restore_flow_version(
    flow_id: str,
    version: int,
    body: DraftRestoreIn,
    ctx: WorkspaceDep,
    deps: DepsDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    """Restore to draft: copy version N's definition into
    the draft and **publish nothing** — the live version and the triggers stay
    as they are until the author publishes. Unlike rollback (which republishes)
    any version is a valid source, gate-failed ones included: restoring a
    blocked version to fix it is the point. It is a draft edit, so it records a
    `restore` revision (the draft it replaces stays in Draft history) and a
    code-managed flow needs the override. Only this flow's draft is written:
    the drafts of the children it runs are left as they are."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        row = (
            await conn.execute(
                text("SELECT v.definition" + _VERSION_FROM + " AND v.version = :ver"),
                {"fid": flow_id, "ws": ctx.workspace_id, "ver": version},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no version {version}")
    return await _restore_draft(
        flow_id,
        # A draft follows its agents' latest versions, so no pins.
        strip_agent_pins(FlowDefinition.model_validate(row.definition)),
        body,
        ctx,
        deps,
        restored_from=None,
        action="flow.version_restore",
        metadata={"version": version},
        edit_session=edit_session,
    )

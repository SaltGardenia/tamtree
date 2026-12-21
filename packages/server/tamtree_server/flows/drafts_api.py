"""Studio flow surface: the editor's edit lock and the draft revision history (list, read,
restore).
"""

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import (
    FlowValidationError,
    compute_execution_order,
)
from tamtree_kernel import FlowDefinition, WorkspaceContext

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.authz import (
    AuthzDep,
)
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.flows.edit_lock import (
    SESSION_HEADER,
    acquire_edit_lock,
    release_edit_lock,
    take_over_edit_lock,
)
from tamtree_server.flows.studio_shared import (
    DraftRestoreIn,
    EditLockOut,
    EditSessionDep,
    StudioFlowOut,
    _edit_lock_out,
    _fetch_flow,
    _restore_draft,
    _session_user_id,
)
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.v1.api import (
    DEFAULT_PAGE_LIMIT,
    ApiError,
    DepsDep,
    FlowValidationApiError,
    _page_query,
)

drafts_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

_tx = workspace_tx


class DraftRevisionOut(BaseModel):
    """One `flow_draft_revisions` checkpoint, as Draft history lists it.
    `updated_at` moves while an editor checkpoint is still open. `summary` is
    `draft_history.summarize`'s change list against the revision before."""

    id: str
    source: Literal[
        "editor", "restore", "rollback", "proposal", "push", "import", "baseline", "api"
    ]
    author_id: str | None = None
    author_name: str | None = None
    summary: dict[str, Any] = {}
    restored_from: str | None = None
    created_at: datetime
    updated_at: datetime


class DraftRevisionDetailOut(DraftRevisionOut):
    """A revision plus the full draft it holds (the diff view's data source)."""

    definition: FlowDefinition


class DraftPublishMarkerOut(BaseModel):
    """A publish that falls inside the listed revisions' span, so the list can
    say "Published as v7" between them. Read from `flow_versions`."""

    version: int
    status: Literal["pending_gate", "published", "blocked", "archived"]
    published_at: datetime


class DraftRevisionPage(BaseModel):
    items: list[DraftRevisionOut]
    published: list[DraftPublishMarkerOut] = []
    next_cursor: str | None = None


class DraftRestoreStepIn(DraftRestoreIn):
    node_id: str


# -- Edit lock ---------------------------------------------


def _require_edit_session(edit_session: str | None) -> str:
    if not edit_session:
        raise ApiError(422, "validation_error", f"the {SESSION_HEADER} header names the editor tab")
    return edit_session


def _require_user(ctx: WorkspaceContext) -> str:
    user_id = _session_user_id(ctx)
    if user_id is None:
        raise ApiError(403, "forbidden", "only a signed-in person can hold an edit lock")
    return user_id


@drafts_router.post("/flows/{flow_id}/edit-lock")
async def acquire_flow_edit_lock(
    flow_id: str, ctx: WorkspaceDep, deps: DepsDep, edit_session: EditSessionDep = None
) -> EditLockOut:
    """Acquire or renew this tab's edit lock (every ~20 s while the author is
    active). Held by someone else: 200 with `held: false` and the holder — the
    editor goes read-only; it is not an error to be second."""
    session = _require_edit_session(edit_session)
    user_id = _require_user(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        held, lock = await acquire_edit_lock(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            user_id=user_id,
            session_id=session,
        )
    return _edit_lock_out(lock, held=held)


@drafts_router.delete("/flows/{flow_id}/edit-lock", status_code=204)
async def release_flow_edit_lock(
    flow_id: str, ctx: WorkspaceDep, deps: DepsDep, edit_session: EditSessionDep = None
) -> Response:
    """Let go on leaving the editor (a `keepalive` fetch on `pagehide`). A
    release from a tab that doesn't hold the lock changes nothing."""
    session = _require_edit_session(edit_session)
    user_id = _require_user(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        await release_edit_lock(conn, flow_id=flow_id, session_id=session, user_id=user_id)
    return Response(status_code=204)


@drafts_router.post("/flows/{flow_id}/edit-lock/take-over")
async def take_over_flow_edit_lock(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    edit_session: EditSessionDep = None,
) -> EditLockOut:
    """Take the lock from someone who stopped renewing it (stale), or — holding
    `override:edit-lock` (admin by default) — at any time. 409 while it is live
    for anyone else. Audited."""
    session = _require_edit_session(edit_session)
    user_id = _require_user(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        previous, taken = await take_over_edit_lock(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            user_id=user_id,
            session_id=session,
            # Phase 2 narrows this to `can_on` with the flow's project.
            is_admin=authz.can("override:edit-lock"),
        )
        await record_audit(
            conn,
            ctx,
            action="flow.edit_lock_takeover",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "from_user_id": previous.user_id if previous else None,
                "was_stale": previous.stale if previous else None,
            },
        )
    return _edit_lock_out(taken, held=True)


# -- draft history ---------------------------------------------------------------

_DRAFT_COLUMNS = (
    "d.id, d.source, d.author_id, d.summary, d.restored_from, d.created_at, d.updated_at,"
    " u.display_name AS author_name"
)


_DRAFT_FROM = (
    " FROM flow_draft_revisions d LEFT JOIN users u ON u.id = d.author_id"
    " WHERE d.flow_id = :fid AND d.workspace_id = :ws"
)


def _draft_out(row: Any) -> DraftRevisionOut:
    return DraftRevisionOut(
        id=str(row.id),
        source=row.source,
        author_id=str(row.author_id) if row.author_id is not None else None,
        author_name=row.author_name,
        summary=row.summary or {},
        restored_from=str(row.restored_from) if row.restored_from is not None else None,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _fetch_draft_revision(
    conn: AsyncConnection, ctx: WorkspaceContext, flow_id: str, revision_id: str
) -> tuple[DraftRevisionOut, FlowDefinition]:
    _page_query(1, revision_id)  # a malformed id is a 422, not a 500
    row = (
        await conn.execute(
            text(f"SELECT d.definition, {_DRAFT_COLUMNS}{_DRAFT_FROM} AND d.id = :rev"),
            {"fid": flow_id, "ws": ctx.workspace_id, "rev": revision_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no draft revision {revision_id}")
    try:
        definition = FlowDefinition.model_validate(row.definition)
    except ValidationError as error:
        raise ApiError(
            409, "revision_unreadable", "this revision no longer reads as a flow definition"
        ) from error
    return _draft_out(row), definition


@drafts_router.get("/flows/{flow_id}/drafts")
async def list_draft_revisions(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
) -> DraftRevisionPage:
    """The draft's checkpoints, newest first (uuid7 ids are time-ordered), with
    the publishes that fall inside the page's span for the list's markers."""
    limit, cursor = _page_query(limit, cursor)
    params: dict[str, Any] = {"fid": flow_id, "ws": ctx.workspace_id, "limit": limit}
    after = ""
    if cursor is not None:
        after = " AND d.id < :cursor"
        params["cursor"] = cursor
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_DRAFT_COLUMNS}{_DRAFT_FROM}{after} ORDER BY d.id DESC LIMIT :limit"
                ),
                params,
            )
        ).all()
        next_cursor = str(rows[-1].id) if len(rows) == limit else None
        # The span: from this page's oldest checkpoint (or the beginning, on the
        # last page) up to the previous page's oldest (or now, on the first).
        span = ["v.flow_id = :fid"]
        if next_cursor is not None:
            span.append("v.published_at >= :lower")
            params["lower"] = rows[-1].created_at
        if cursor is not None:
            span.append(
                "v.published_at < (SELECT created_at FROM flow_draft_revisions WHERE id = :cursor)"
            )
        markers = (
            await conn.execute(
                text(
                    "SELECT v.version, v.status, v.published_at FROM flow_versions v"
                    f" WHERE {' AND '.join(span)} ORDER BY v.published_at DESC"
                ),
                params,
            )
        ).all()
    return DraftRevisionPage(
        items=[_draft_out(row) for row in rows],
        published=[
            DraftPublishMarkerOut(version=m.version, status=m.status, published_at=m.published_at)
            for m in markers
        ],
        next_cursor=next_cursor,
    )


@drafts_router.get("/flows/{flow_id}/drafts/{revision_id}")
async def get_draft_revision(
    flow_id: str, revision_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> DraftRevisionDetailOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        revision, definition = await _fetch_draft_revision(conn, ctx, flow_id, revision_id)
    return DraftRevisionDetailOut(**revision.model_dump(), definition=definition)


@drafts_router.post("/flows/{flow_id}/drafts/{revision_id}/restore")
async def restore_draft_revision(
    flow_id: str,
    revision_id: str,
    body: DraftRestoreIn,
    ctx: WorkspaceDep,
    deps: DepsDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    """Put a revision's whole draft back. A restore is an edit like any other:
    it writes through the save path and records its own `restore` revision, so
    the draft it replaces stays in history and the restore can be undone."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        _, definition = await _fetch_draft_revision(conn, ctx, flow_id, revision_id)
    return await _restore_draft(
        flow_id,
        definition,
        body,
        ctx,
        deps,
        restored_from=revision_id,
        action="flow.draft_restore",
        metadata={"revision_id": revision_id},
        edit_session=edit_session,
    )


@drafts_router.post("/flows/{flow_id}/drafts/{revision_id}/restore-step")
async def restore_draft_step(
    flow_id: str,
    revision_id: str,
    body: DraftRestoreStepIn,
    ctx: WorkspaceDep,
    deps: DepsDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    """Put one step back as it was in a revision: its params, settings,
    credentials and note (the canvas position stays where it is now). A step
    deleted since comes back with the revision's connections whose other end
    still exists."""
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        _, past = await _fetch_draft_revision(conn, ctx, flow_id, revision_id)
    node = next((n for n in past.nodes if n.id == body.node_id), None)
    if node is None:
        raise ApiError(404, "not_found", f"revision {revision_id} has no step {body.node_id!r}")
    if not current.draft_definition:
        raise ApiError(409, "conflict", "the flow has no draft to restore a step into")
    draft = FlowDefinition.model_validate(current.draft_definition)
    present = next((n for n in draft.nodes if n.id == node.id), None)
    if present is not None:
        draft.nodes = [
            node.model_copy(update={"position": present.position}) if n.id == node.id else n
            for n in draft.nodes
        ]
    else:
        from tamtree_server.plugins.declarative import resolve_node_manifests

        ids = {n.id for n in draft.nodes} | {node.id}
        draft.nodes = [*draft.nodes, node]
        draft.connections = [
            *draft.connections,
            *(
                c
                for c in past.connections
                if node.id in (c.from_node, c.to_node)
                and c.from_node in ids
                and c.to_node in ids
                and c not in draft.connections
            ),
        ]
        manifests = await resolve_node_manifests(
            deps.registry, workspace_id=ctx.workspace_id, engine=deps.db
        )
        try:
            draft.nodes_in_order = compute_execution_order(draft, manifests)
        except FlowValidationError as error:
            raise FlowValidationApiError(error.issues) from error
    return await _restore_draft(
        flow_id,
        draft,
        body,
        ctx,
        deps,
        restored_from=revision_id,
        action="flow.draft_restore",
        metadata={"revision_id": revision_id},
        edit_session=edit_session,
    )

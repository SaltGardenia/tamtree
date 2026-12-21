"""Online quality — user feedback capture + auto-seeding.

Two surfaces share the `feedback` table:

- `/v1/runs/{id}/feedback` (public API, no session — operates in
  `V1Deps.workspace_id` like the rest of `/v1`) records a rating + comment on a
  finished run. `end_user_id` is resolved from the run's conversation at write
  time so a GDPR erase can catch feedback left outside the conversation chain.
  Negative feedback (rating <= 2) auto-seeds an `eval_cases(source='feedback')`
  row into a per-workspace "User feedback" suite: the loop that turns real
  dissatisfaction into a regression the promotion gate can guard against.
  Seeding is best-effort and deduped one-per-run; the feedback row is always
  recorded even when there is no trigger payload to seed from.
- `/api/feedback` (studio session) lists feedback for the dashboard, newest
  first, optionally filtered to one flow or one source.
- `/api/runs/{id}/feedback` (studio session): a
  builder's thumb and note on a turn, `source = 'studio'` with its author, and
  that run's feedback. Never seeds a case (P2-a). Append-only like the rest: a
  changed thumb is a new row, and the newest one is the run's.
"""

import json
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.evals.api import _case_input_from_doc, _normalize_assertions
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps, scope

__all__ = ["feedback_router", "feedback_runs_router", "feedback_v1_router"]

feedback_v1_router = APIRouter(prefix="/v1")
feedback_router = APIRouter(prefix="/api/feedback", dependencies=[Depends(require_workspace)])
feedback_runs_router = APIRouter(prefix="/api/runs", dependencies=[Depends(require_workspace)])

_FEEDBACK_SUITE_NAME = "User feedback"
_FEEDBACK_SUITE_DESC = "Cases auto-seeded from negative user feedback"
_NEGATIVE_RATING = 2  # rating <= this seeds a regression case
_COMMENT_RUBRIC_CAP = 2000  # clip a long comment before it lands in a rubric


# -- schemas ----------------------------------------------------------------


FeedbackSource = Literal["end_user", "studio"]


class FeedbackCreate(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=10_000)


class FeedbackOut(BaseModel):
    id: str
    run_id: str
    rating: int
    comment: str
    seeded_case_id: str | None
    created_at: datetime


class FeedbackListOut(FeedbackOut):
    flow_id: str
    #: `end_user` (the `/v1` route) or `studio` (a builder, in the editor).
    source: FeedbackSource = "end_user"
    author_user_id: str | None = None


class FeedbackPage(BaseModel):
    items: list[FeedbackListOut]


# -- seeding ----------------------------------------------------------------


async def _seed_feedback_case(
    conn: AsyncConnection,
    deps: V1Deps,
    workspace_id: str,
    run_id: str,
    input_ref: str | None,
    comment: str,
) -> str | None:
    """Seed (once per run) an `eval_cases(source='feedback')` row from a run's
    trigger input. Returns the case id, or None when there is nothing to seed
    (already seeded, no object store, no input ref, or an unreadable doc)."""
    exists = (
        await conn.execute(
            text("SELECT 1 FROM eval_cases WHERE source = 'feedback' AND source_run_id = :run_id"),
            {"run_id": run_id},
        )
    ).first()
    if exists is not None:
        return None

    if deps.object_store is None or input_ref is None:
        return None
    doc = await deps.object_store.get_json(input_ref)
    if doc is None:
        return None
    case_input = _case_input_from_doc(doc)

    # Find-or-create the workspace's feedback suite (unique per workspace by name).
    suite_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO eval_suites (id, workspace_id, name, description)"
            " VALUES (:id, :ws, :name, :description)"
            # The partial index of shared suites (migration 1791300000).
            " ON CONFLICT (workspace_id, name) WHERE flow_id IS NULL DO NOTHING"
        ),
        {
            "id": suite_id,
            "ws": workspace_id,
            "name": _FEEDBACK_SUITE_NAME,
            "description": _FEEDBACK_SUITE_DESC,
        },
    )
    suite_id = (
        await conn.execute(
            text("SELECT id FROM eval_suites WHERE workspace_id = :ws AND name = :name"),
            {"ws": workspace_id, "name": _FEEDBACK_SUITE_NAME},
        )
    ).scalar_one()

    rubric = "The response fulfils the user's request."
    if comment:
        rubric += (
            "\n\nA previous response to this input was rated unsatisfactory by the"
            f" user, with this feedback:\n{comment[:_COMMENT_RUBRIC_CAP]}\n"
            "The response must not repeat that failure."
        )
    assertions_json = _normalize_assertions([{"type": "judge", "rubric": rubric, "threshold": 3.5}])

    case_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO eval_cases"
            " (id, workspace_id, suite_id, name, input, assertions, weight, source,"
            "  source_run_id)"
            " VALUES (:id, :ws, :suite_id, :name, CAST(:input AS jsonb),"
            " CAST(:assertions AS jsonb), 1, 'feedback', :source_run_id)"
        ),
        {
            "id": case_id,
            "ws": workspace_id,
            "suite_id": str(suite_id),
            "name": f"feedback {run_id[:8]}",
            "input": json.dumps(case_input),
            "assertions": assertions_json,
            "source_run_id": run_id,
        },
    )
    return case_id


# -- routes -----------------------------------------------------------------


@feedback_v1_router.post(
    "/runs/{run_id}/feedback", status_code=201, dependencies=[scope("run:flow")]
)
async def create_feedback(run_id: str, body: FeedbackCreate, deps: DepsDep) -> FeedbackOut:
    async with _tx(deps, deps.workspace_id) as conn:
        run = (
            await conn.execute(
                text(
                    "SELECT r.id, r.input_ref, c.end_user_id FROM runs r"
                    " LEFT JOIN conversations c ON c.id = r.conversation_id"
                    " WHERE r.id = :run_id"
                ),
                {"run_id": run_id},
            )
        ).first()
        if run is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")

        # Seed before the INSERT so seeded_case_id lands in one statement:
        # `tamtree_app` holds no UPDATE grant on `feedback` (append +
        # GDPR-erase only).
        seeded_case_id: str | None = None
        if body.rating <= _NEGATIVE_RATING:
            seeded_case_id = await _seed_feedback_case(
                conn, deps, deps.workspace_id, run_id, run.input_ref, body.comment
            )

        feedback_id = str(uuid7())
        created = (
            await conn.execute(
                text(
                    "INSERT INTO feedback"
                    " (id, workspace_id, run_id, end_user_id, rating, comment, seeded_case_id)"
                    " VALUES (:id, :ws, :run_id, :end_user_id, :rating, :comment, :seeded_case_id)"
                    " RETURNING created_at"
                ),
                {
                    "id": feedback_id,
                    "ws": deps.workspace_id,
                    "run_id": run_id,
                    "end_user_id": run.end_user_id,
                    "rating": body.rating,
                    "comment": body.comment,
                    "seeded_case_id": seeded_case_id,
                },
            )
        ).first()
        assert created is not None

    return FeedbackOut(
        id=feedback_id,
        run_id=run_id,
        rating=body.rating,
        comment=body.comment,
        seeded_case_id=seeded_case_id,
        created_at=created.created_at,
    )


@feedback_router.get("")
async def list_feedback(
    ctx: WorkspaceDep,
    deps: DepsDep,
    flow_id: str | None = None,
    source: FeedbackSource | None = None,
    limit: int = 50,
) -> FeedbackPage:
    limit = max(1, min(limit, 200))
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    if flow_id is not None:
        clauses.append("r.flow_id = :flow_id")
        params["flow_id"] = flow_id
    if source is not None:
        clauses.append("f.source = :source")
        params["source"] = source
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT f.id, f.run_id, r.flow_id, f.rating, f.comment,"
                    " f.seeded_case_id, f.created_at, f.source, f.author_user_id"
                    " FROM feedback f JOIN runs r ON r.id = f.run_id"
                    f"{where} ORDER BY f.created_at DESC LIMIT :limit"
                ),
                params,
            )
        ).all()
    return FeedbackPage(
        items=[
            FeedbackListOut(
                id=str(row.id),
                run_id=str(row.run_id),
                flow_id=str(row.flow_id),
                rating=int(row.rating),
                comment=str(row.comment),
                seeded_case_id=str(row.seeded_case_id) if row.seeded_case_id else None,
                created_at=row.created_at,
                source=row.source,
                author_user_id=str(row.author_user_id) if row.author_user_id else None,
            )
            for row in rows
        ]
    )


# -- Studio: a builder's thumb on a turn ---------

_FEEDBACK_COLUMNS = (
    "f.id, f.run_id, r.flow_id, f.rating, f.comment, f.seeded_case_id, f.created_at,"
    " f.source, f.author_user_id"
)


def _list_out(row: Any) -> FeedbackListOut:
    return FeedbackListOut(
        id=str(row.id),
        run_id=str(row.run_id),
        flow_id=str(row.flow_id),
        rating=int(row.rating),
        comment=str(row.comment),
        seeded_case_id=str(row.seeded_case_id) if row.seeded_case_id else None,
        created_at=row.created_at,
        source=row.source,
        author_user_id=str(row.author_user_id) if row.author_user_id else None,
    )


@feedback_runs_router.post("/{run_id}/feedback", status_code=201)
async def create_studio_feedback(
    run_id: str, body: FeedbackCreate, ctx: WorkspaceDep, deps: DepsDep
) -> FeedbackListOut:
    """A builder's rating (the editor sends 5 for a thumb up, 1 for down)
    and note on a run. `source = 'studio'`, the author from the session, no
    end user and no seeded case (P2-a)."""
    author = ctx.principal.removeprefix("user:") if ctx.principal.startswith("user:") else None
    async with _tx(deps, ctx.workspace_id) as conn:
        exists = (
            await conn.execute(text("SELECT 1 FROM runs WHERE id = :run_id"), {"run_id": run_id})
        ).first()
        if exists is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")
        feedback_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO feedback"
                " (id, workspace_id, run_id, rating, comment, source, author_user_id)"
                " VALUES (:id, :ws, :run_id, :rating, :comment, 'studio', :author)"
            ),
            {
                "id": feedback_id,
                "ws": ctx.workspace_id,
                "run_id": run_id,
                "rating": body.rating,
                "comment": body.comment,
                "author": author,
            },
        )
        row = (
            await conn.execute(
                text(
                    f"SELECT {_FEEDBACK_COLUMNS} FROM feedback f JOIN runs r ON r.id = f.run_id"
                    " WHERE f.id = :id"
                ),
                {"id": feedback_id},
            )
        ).one()
    return _list_out(row)


@feedback_runs_router.get("/{run_id}/feedback")
async def list_run_feedback(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> FeedbackPage:
    """Every rating left on one run, from either source, newest first —
    the first one is the run's current thumb."""
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_FEEDBACK_COLUMNS} FROM feedback f JOIN runs r ON r.id = f.run_id"
                    " WHERE f.run_id = :run_id ORDER BY f.created_at DESC, f.id DESC LIMIT 50"
                ),
                {"run_id": run_id},
            )
        ).all()
    return FeedbackPage(items=[_list_out(row) for row in rows])

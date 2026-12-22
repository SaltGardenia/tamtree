"""Try a crew turn on the draft.

`POST /api/runs/{id}/try-on-draft` re-runs one finished turn of a crew
conversation against the flow's current draft: its message with the turns
before it replayed (`crew_turns.crew_turn_input`), on a fresh synthetic
thread (`conversation_id == run_id`) so no real conversation is touched, and
simulated — tools that change things are mocked, as in an eval case. The new
run is `replay_of_run_id = <turn>`, `replay_scope = 'turn'`: the studio's run
lists leave it out (P2-b) and `GET /api/runs/{id}/tries` finds it, newest
first, for the inspector's side-by-side.
"""

from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from tamtree_engine import CrewRunInput, draft_definition_key, trigger_input_key
from tamtree_engine.workflows.crew import CrewWorkflow
from tamtree_kernel.ids import uuid7

from tamtree_server.agents.crew_turns import crew_turn_input
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.runs.admission import check_budget, check_concurrency
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run, start_run
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["turn_try_router"]

turn_try_router = APIRouter(prefix="/api/runs", dependencies=[Depends(require_workspace)])

_SETTLED = ("succeeded", "failed", "cancelled")


class TurnTryOut(BaseModel):
    run_id: str
    replay_of_run_id: str


class TurnTry(BaseModel):
    id: str
    status: str
    created_at: datetime
    completed_at: datetime | None = None


class TurnTryPage(BaseModel):
    items: list[TurnTry]


@turn_try_router.post("/{run_id}/try-on-draft", status_code=202)
async def try_turn_on_draft(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> TurnTryOut:
    """One simulated run of this turn on the current draft. `409` unless
    the run is a finished turn of a crew conversation whose message was
    recorded, and the flow has a draft."""
    if deps.temporal is None or deps.object_store is None:
        raise ApiError(500, "internal", "temporal or the object store is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT r.flow_id, r.conversation_id, r.status, f.flow_type,"
                    " f.draft_definition, f.task_queue"
                    " FROM runs r JOIN flows f ON f.id = r.flow_id WHERE r.id = :id"
                ),
                {"id": run_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")
        if row.flow_type != "crew" or row.conversation_id is None:
            raise ApiError(409, "conflict", "only a turn of a crew conversation can be tried")
        if str(row.status) not in _SETTLED:
            raise ApiError(409, "conflict", f"run {run_id} is still {row.status}")
        if not row.draft_definition:
            raise ApiError(409, "conflict", f"flow {row.flow_id} has no draft definition")
        replay = await crew_turn_input(conn, deps.object_store, run_id, str(row.conversation_id))
        if replay is None:
            raise ApiError(409, "conflict", "this turn's message was not recorded")
        await check_budget(conn, ctx.workspace_id)
        await check_concurrency(conn, ctx.workspace_id)
        new_id = str(uuid7())
        await deps.object_store.put_json(
            draft_definition_key(ctx.workspace_id, new_id), row.draft_definition
        )
        await deps.object_store.put_json(
            trigger_input_key(ctx.workspace_id, new_id), {"main": [{"json": replay}]}
        )
        # Audited like every other admission (it was not before).
        await admit_run(
            conn,
            NewRun(
                id=new_id,
                workspace_id=ctx.workspace_id,
                flow_id=str(row.flow_id),
                flow_version=0,
                trigger_type="api",
                replay_of_run_id=run_id,
                replay_scope="turn",
            ),
            audit=RunAudit(ctx=ctx, metadata={"surface": "studio", "replay_of": run_id}),
        )
    await start_run(
        deps.temporal,
        CrewWorkflow.run,
        CrewRunInput(
            run_id=new_id,
            flow_id=str(row.flow_id),
            flow_version=0,
            workspace_id=ctx.workspace_id,
            # The synthetic thread a try replays history on; no conversation
            # row matches it, so finalizing touches none.
            conversation_id=new_id,
            simulate=True,
        ),
        run_id=new_id,
        task_queue=str(row.task_queue),
    )
    return TurnTryOut(run_id=new_id, replay_of_run_id=run_id)


@turn_try_router.get("/{run_id}/tries")
async def list_turn_tries(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> TurnTryPage:
    """This turn's tries on the draft, newest first."""
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, status, created_at, completed_at FROM runs"
                    " WHERE replay_of_run_id = :id AND replay_scope = 'turn'"
                    " ORDER BY created_at DESC, id DESC LIMIT 10"
                ),
                {"id": run_id},
            )
        ).all()
    return TurnTryPage(
        items=[
            TurnTry(
                id=str(r.id),
                status=str(r.status),
                created_at=r.created_at,
                completed_at=r.completed_at,
            )
            for r in rows
        ]
    )

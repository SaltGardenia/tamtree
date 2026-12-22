"""Queueing an eval run: shared by `POST /api/eval-suites/{id}/run` and
`POST /api/assistant/evals/run`.

Boot-safe on purpose: it imports no plugin package (`tamtree_evals`), so the
Ask routes, which load with the API, can use it at import time.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import V1Deps
from tamtree_server.runs.admission import check_budget

__all__ = [
    "EVAL_RUN_COLUMNS",
    "EvalRunOut",
    "eval_run_out",
    "insert_eval_run",
    "require_runnable_cases",
    "start_eval_run",
    "store_definition",
]

EVAL_RUN_COLUMNS = (
    "id, suite_id, flow_id, flow_version, status, score, error, created_at, completed_at"
)


class EvalRunOut(BaseModel):
    id: str
    suite_id: str
    flow_id: str
    flow_version: int
    status: str
    score: float | None
    error: str | None
    created_at: datetime
    completed_at: datetime | None


def eval_run_out(row: Any) -> EvalRunOut:
    return EvalRunOut(
        id=str(row.id),
        suite_id=str(row.suite_id),
        flow_id=str(row.flow_id),
        flow_version=int(row.flow_version),
        status=str(row.status),
        score=float(row.score) if row.score is not None else None,
        error=str(row.error) if row.error else None,
        created_at=row.created_at,
        completed_at=row.completed_at,
    )


async def require_runnable_cases(
    conn: AsyncConnection, suite_id: str, case_ids: list[str] | None
) -> None:
    """404 without the suite, 422 when it (or the picked subset) has no case."""
    suite = (
        await conn.execute(text("SELECT 1 FROM eval_suites WHERE id = :id"), {"id": suite_id})
    ).first()
    if suite is None:
        raise ApiError(404, "not_found", f"eval suite {suite_id} not found")
    cases = (
        await conn.execute(
            text(
                "SELECT COUNT(*) AS n FROM eval_cases WHERE suite_id = :id"
                " AND (CAST(:ids AS uuid[]) IS NULL OR id = ANY(CAST(:ids AS uuid[])))"
            ),
            {"id": suite_id, "ids": case_ids},
        )
    ).scalar_one()
    if not int(cases):
        raise ApiError(422, "suite_has_no_cases", "add at least one case before running")


async def store_definition(
    deps: V1Deps, workspace_id: str, eval_run_id: str, snapshot: dict[str, Any]
) -> str:
    """Store the definition a draft eval run runs, so a later edit cannot
    change it mid-run. Returns its object-store key."""
    assert deps.object_store is not None
    ref = f"ws/{workspace_id}/eval-runs/{eval_run_id}/definition.json"
    await deps.object_store.put_json(ref, snapshot)
    return ref


async def insert_eval_run(
    conn: AsyncConnection,
    workspace_id: str,
    eval_run_id: str,
    *,
    suite_id: str,
    flow_id: str,
    version: int,
    definition_ref: str | None,
    case_ids: list[str] | None,
) -> EvalRunOut:
    """Queue the eval run's row, after the budget check (it spends real tokens)."""
    await check_budget(conn, workspace_id)
    row = (
        await conn.execute(
            text(
                "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version,"
                " definition_ref, case_ids)"
                " VALUES (:id, :ws, :suite_id, :flow_id, :version, :definition_ref,"
                " CAST(:case_ids AS uuid[]))"
                f" RETURNING {EVAL_RUN_COLUMNS}"
            ),
            {
                "id": eval_run_id,
                "ws": workspace_id,
                "suite_id": suite_id,
                "flow_id": flow_id,
                "version": version,
                "definition_ref": definition_ref,
                "case_ids": case_ids,
            },
        )
    ).first()
    assert row is not None
    return eval_run_out(row)


async def start_eval_run(deps: V1Deps, workspace_id: str, eval_run_id: str) -> None:
    """Start the system workflow that fans the cases out, once the row is committed."""
    from tamtree_engine import TQ_DEFAULT, EvalRunInput
    from tamtree_engine.workflows.evals import EvalRunWorkflow

    assert deps.temporal_system is not None
    await deps.temporal_system.start_workflow(
        EvalRunWorkflow.run,
        EvalRunInput(workspace_id=workspace_id, eval_run_id=eval_run_id),
        id=f"eval-run-{eval_run_id}",
        task_queue=TQ_DEFAULT,
    )

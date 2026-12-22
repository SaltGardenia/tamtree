"""Headless eval surface on ``/v1`` (API-key auth).

The studio eval surface (:mod:`tamtree_server.evals.api`, ``/api/eval-suites``)
authenticates with session cookies only, so ``tamtree eval run`` — which speaks
API keys like the rest of the CLI — has no path to trigger a suite. This module
exposes the minimal **read + trigger** subset of the eval surface under
``/v1``, reusing the exact same DB rows, :class:`EvalRunWorkflow`, and
``PgEvalGateway`` as the studio routes; nothing here re-implements eval scoring.

Scopes: triggering a run needs ``run:flow`` — an eval run fans out to
child runs that spend real tokens, so it is a run trigger. Reading suites (for
name→id resolution) and polling an eval run's verdict need ``read:runs``.
Together they are the CI posture: a key scoped to exactly ``run:flow`` +
``read:runs`` can run a gate and read nothing else.

The gate threshold is **not** stored per suite (the promotion gate stores its
own per-gate thresholds; a standalone eval run has none), so the CLI applies
``--min-score`` (default ``1.0``) against the returned weighted ``score``.
"""

from fastapi import APIRouter
from sqlalchemy import text
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.authz import flow_filter, require_on, resolve_ref
from tamtree_server.evals.api import _SUITE_SELECT as SUITE_SELECT
from tamtree_server.evals.api import (
    EvalRunCreate,
    EvalRunDetail,
    EvalRunPage,
    EvalSuitePage,
    _require_suite,
    _suite_out,
    eval_target_version,
    require_one_target,
)
from tamtree_server.evals.runs import EVAL_RUN_COLUMNS, EvalRunOut
from tamtree_server.evals.runs import eval_run_out as _eval_run_out
from tamtree_server.platform.deps import workspace_tx as _eval_tx
from tamtree_server.v1.api import ApiError, DepsDep, V1AuthzDep, check_budget, scope

__all__ = ["evals_v1_router"]

evals_v1_router = APIRouter(prefix="/v1")


@evals_v1_router.get("/eval-suites", dependencies=[scope("read:runs", partial="handler")])
async def list_suites_v1(deps: DepsDep, authz: V1AuthzDep) -> EvalSuitePage:
    """Every eval suite in the workspace (id, name, case count) — the read the
    CLI uses to resolve a suite name to its id before a headless run. A key
    limited to some projects sees the shared suites and its projects' flows'."""
    scope_sql, params = flow_filter(authz, "read:runs", "s.flow_id")
    async with _eval_tx(deps, deps.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    f"{SUITE_SELECT} WHERE (s.flow_id IS NULL OR {scope_sql})"
                    " GROUP BY s.id ORDER BY s.name"
                ),
                params,
            )
        ).all()
    return EvalSuitePage(items=[_suite_out(row) for row in rows])


@evals_v1_router.post(
    "/eval-suites/{suite_id}/run", status_code=202, dependencies=[scope("run:flow")]
)
async def trigger_eval_run_v1(
    suite_id: str, body: EvalRunCreate, deps: DepsDep, authz: V1AuthzDep
) -> EvalRunOut:
    """Run the suite against a flow's published version headlessly (202): every
    case fans out as a child run through the tamtree-system ``EvalRunWorkflow``,
    exactly as the studio trigger does. Poll ``GET …/runs/{eval_run_id}`` for the
    verdict."""
    require_one_target(body)
    if deps.temporal_system is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    eval_run_id = str(uuid7())
    async with _eval_tx(deps, deps.workspace_id) as conn:
        await _require_suite(conn, suite_id)
        cases = (
            await conn.execute(
                text("SELECT COUNT(*) AS n FROM eval_cases WHERE suite_id = :id"),
                {"id": suite_id},
            )
        ).scalar_one()
        if not int(cases):
            raise ApiError(422, "suite_has_no_cases", "add at least one case before running")
        flow = (
            await conn.execute(
                text(
                    "SELECT f.id, v.version FROM flows f"
                    " LEFT JOIN flow_versions v ON v.id = f.active_version_id"
                    " WHERE f.id = :id"
                ),
                {"id": body.flow_id},
            )
        ).first()
        if flow is None:
            raise ApiError(404, "not_found", f"flow {body.flow_id} not found")
        # The flow is named in the body.
        require_on(authz, "run:flow", await resolve_ref(conn, "flow", str(body.flow_id)))
        if body.flow_version is not None:
            # A chosen published version (additive; the live one otherwise).
            version = await eval_target_version(conn, body.flow_id, body.flow_version)
        elif flow.version is None:
            raise ApiError(409, "conflict", f"flow {body.flow_id} has no published version")
        else:
            version = int(flow.version)
        await check_budget(conn, deps.workspace_id)  # Eval runs spend real tokens
        row = (
            await conn.execute(
                text(
                    "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version)"
                    " VALUES (:id, :ws, :suite_id, :flow_id, :version)"
                    f" RETURNING {EVAL_RUN_COLUMNS}"
                ),
                {
                    "id": eval_run_id,
                    "ws": deps.workspace_id,
                    "suite_id": suite_id,
                    "flow_id": body.flow_id,
                    "version": version,
                },
            )
        ).first()
    assert row is not None
    from tamtree_engine import TQ_DEFAULT, EvalRunInput
    from tamtree_engine.workflows.evals import EvalRunWorkflow

    await deps.temporal_system.start_workflow(
        EvalRunWorkflow.run,
        EvalRunInput(workspace_id=deps.workspace_id, eval_run_id=eval_run_id),
        id=f"eval-run-{eval_run_id}",
        task_queue=TQ_DEFAULT,
    )
    return _eval_run_out(row)


@evals_v1_router.get("/eval-suites/{suite_id}/runs", dependencies=[scope("read:runs")])
async def list_eval_runs_v1(suite_id: str, deps: DepsDep) -> EvalRunPage:
    async with _eval_tx(deps, deps.workspace_id) as conn:
        await _require_suite(conn, suite_id)
        rows = (
            await conn.execute(
                text(
                    f"SELECT {EVAL_RUN_COLUMNS} FROM eval_runs"
                    " WHERE suite_id = :id ORDER BY id DESC"
                ),
                {"id": suite_id},
            )
        ).all()
    return EvalRunPage(items=[_eval_run_out(row) for row in rows])


@evals_v1_router.get(
    "/eval-suites/{suite_id}/runs/{eval_run_id}", dependencies=[scope("read:runs")]
)
async def get_eval_run_v1(suite_id: str, eval_run_id: str, deps: DepsDep) -> EvalRunDetail:
    """Poll one eval run to its verdict: ``status`` reaches ``succeeded`` (with a
    weighted ``score`` in ``[0,1]``) or ``failed`` (``error`` set), and
    ``results`` carries the per-case outcomes the CLI prints with ``--json``."""
    import json

    async with _eval_tx(deps, deps.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    f"SELECT {EVAL_RUN_COLUMNS}, results FROM eval_runs"
                    " WHERE id = :id AND suite_id = :suite_id"
                ),
                {"id": eval_run_id, "suite_id": suite_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"eval run {eval_run_id} not found")
    base = _eval_run_out(row)
    results = row.results
    if isinstance(results, str):
        results = json.loads(results)
    return EvalRunDetail(**base.model_dump(), results=results if isinstance(results, list) else [])

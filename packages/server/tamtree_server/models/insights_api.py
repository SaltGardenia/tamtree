"""Insights dashboard surface: `GET /api/insights/summary` — a
single read-only rollup the DashboardPage renders as spend/quality/activity
tiles and charts.

Layering: this module reads only `runs`, `usage_ledger`,
`quality_rollups` and `flows` via plain SQL — it never imports `tamtree_ai`,
so it stays outside the guarded try/except block in `app.py` that other
AI-dependent routers use.

v1 scope choice: eval/test runs count as executions here. The summary is an
"everything that ran" activity view, not a production-only one; separating
them out is deferred until there is a product reason to.
"""

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import text

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.models.cost_bands import cost_band_columns
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import DepsDep

__all__ = ["insights_router"]

insights_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])


# -- schemas ------------------------------------------------------------------


class Totals(BaseModel):
    runs: int
    succeeded: int
    failed: int
    cancelled: int
    active_flows: int
    #: `cost_exact + cost_estimated`. Kept as the headline number, but it is no
    #: longer the whole story — see `cost_bands`.
    cost_usd: float
    #: The band behind `cost_usd`, and the calls it could not include.
    cost_exact: float
    cost_estimated: float
    unpriced_calls: int
    tokens_in: int
    tokens_out: int


class DailyPoint(BaseModel):
    date: str
    runs: int
    failed: int
    cost_usd: float
    avg_duration_ms: int | None


class TopFlow(BaseModel):
    flow_id: str
    name: str
    runs: int
    failed: int
    cost_usd: float
    avg_duration_ms: int | None


class QualityRow(BaseModel):
    flow_id: str
    name: str
    flow_version: int
    day: str
    avg_score: float
    sample_count: int
    drift_alert: bool


class InsightsSummary(BaseModel):
    range_days: int
    totals: Totals
    daily: list[DailyPoint]
    top_flows: list[TopFlow]
    quality: list[QualityRow]


# -- queries ------------------------------------------------------------------

# duration_ms of a completed run = completed_at - started_at, in milliseconds;
# only rows with both timestamps contribute to the average.
_DURATION_MS = (
    "avg(extract(epoch from (completed_at - started_at)) * 1000)"
    " filter (where completed_at is not null and started_at is not null)"
)

_TOTALS_RUNS = (
    "SELECT count(*) AS runs,"
    " count(*) filter (where status = 'succeeded') AS succeeded,"
    " count(*) filter (where status = 'failed') AS failed,"
    " count(*) filter (where status = 'cancelled') AS cancelled"
    " FROM runs"
    " WHERE workspace_id = :ws AND created_at >= now() - make_interval(days => :days)"
)

_TOTALS_USAGE = (
    f"SELECT {cost_band_columns()},"
    " COALESCE(SUM(tokens_in), 0) AS tokens_in,"
    " COALESCE(SUM(tokens_out), 0) AS tokens_out"
    " FROM usage_ledger"
    " WHERE workspace_id = :ws AND created_at >= now() - make_interval(days => :days)"
)

_ACTIVE_FLOWS = (
    "SELECT count(*) FROM flows WHERE workspace_id = :ws AND active_version_id IS NOT NULL"
)

_DAILY = (
    "WITH run_days AS ("
    "  SELECT (created_at AT TIME ZONE 'UTC')::date AS day,"
    "    count(*) AS runs,"
    "    count(*) filter (where status = 'failed') AS failed,"
    f"    {_DURATION_MS} AS avg_ms"
    "  FROM runs"
    "  WHERE workspace_id = :ws AND created_at >= now() - make_interval(days => :days)"
    "  GROUP BY 1"
    "), cost_days AS ("
    "  SELECT (created_at AT TIME ZONE 'UTC')::date AS day, SUM(cost_usd) AS cost"
    "  FROM usage_ledger"
    "  WHERE workspace_id = :ws AND created_at >= now() - make_interval(days => :days)"
    "  GROUP BY 1"
    ")"
    # FULL OUTER, not LEFT. A day is on this chart if runs *started*
    # on it **or** money was spent on it, and those are not the same set: a run
    # started yesterday bills its long tail today, and since authoring spend
    # (the Composer, skillgen, evals) has no run at all. Under the LEFT join
    # every one of those days was dropped silently — spend that is in the
    # headline total and nowhere on the chart under it.
    #
    # Not a generated date spine, deliberately: that would emit a zero row for
    # every quiet day and turn an empty workspace's `daily: []` — which the UI
    # reads as "no data yet" — into thirty rows of nothing.
    " SELECT to_char(COALESCE(r.day, c.day), 'YYYY-MM-DD') AS date,"
    " COALESCE(r.runs, 0) AS runs, COALESCE(r.failed, 0) AS failed,"
    " COALESCE(c.cost, 0) AS cost_usd, r.avg_ms"
    " FROM run_days r FULL OUTER JOIN cost_days c ON c.day = r.day"
    " ORDER BY 1 ASC"
)

_TOP_FLOWS = (
    "WITH flow_runs AS ("
    "  SELECT flow_id, count(*) AS runs,"
    "    count(*) filter (where status = 'failed') AS failed,"
    f"    {_DURATION_MS} AS avg_ms"
    "  FROM runs"
    "  WHERE workspace_id = :ws AND created_at >= now() - make_interval(days => :days)"
    "  GROUP BY flow_id"
    "), flow_cost AS ("
    "  SELECT r.flow_id, SUM(u.cost_usd) AS cost"
    "  FROM usage_ledger u JOIN runs r ON r.id = u.run_id"
    "  WHERE u.workspace_id = :ws AND u.created_at >= now() - make_interval(days => :days)"
    "  GROUP BY r.flow_id"
    ")"
    " SELECT fr.flow_id::text AS flow_id, f.name, fr.runs, fr.failed,"
    " COALESCE(fc.cost, 0) AS cost_usd, fr.avg_ms"
    " FROM flow_runs fr"
    " JOIN flows f ON f.id = fr.flow_id"
    " LEFT JOIN flow_cost fc ON fc.flow_id = fr.flow_id"
    " ORDER BY fr.runs DESC, f.name ASC"
    " LIMIT 10"
)

_QUALITY = (
    "SELECT q.flow_id::text AS flow_id, f.name, q.flow_version,"
    " to_char(q.day, 'YYYY-MM-DD') AS day,"
    " COALESCE(q.avg_score, 0) AS avg_score, q.sample_count, q.drift_alert"
    " FROM quality_rollups q JOIN flows f ON f.id = q.flow_id"
    " WHERE q.workspace_id = :ws"
    " AND q.day >= (now() - make_interval(days => :days))::date"
    " ORDER BY q.day DESC, f.name ASC"
    " LIMIT 50"
)


def _ms(value: float | None) -> int | None:
    return None if value is None else round(value)


# -- routes -------------------------------------------------------------------


@insights_router.get("/insights/summary")
async def insights_summary(
    ctx: WorkspaceDep,
    deps: DepsDep,
    days: int = Query(30, ge=1, le=90),
) -> InsightsSummary:
    params = {"ws": ctx.workspace_id, "days": days}
    async with _tx(deps, ctx.workspace_id) as conn:
        runs = (await conn.execute(text(_TOTALS_RUNS), params)).one()
        usage = (await conn.execute(text(_TOTALS_USAGE), params)).one()
        active_flows = (
            await conn.execute(text(_ACTIVE_FLOWS), {"ws": ctx.workspace_id})
        ).scalar_one()
        daily = (await conn.execute(text(_DAILY), params)).all()
        top_flows = (await conn.execute(text(_TOP_FLOWS), params)).all()
        quality = (await conn.execute(text(_QUALITY), params)).all()

    return InsightsSummary(
        range_days=days,
        totals=Totals(
            runs=int(runs.runs),
            succeeded=int(runs.succeeded),
            failed=int(runs.failed),
            cancelled=int(runs.cancelled),
            active_flows=int(active_flows),
            cost_usd=float(usage.cost_exact) + float(usage.cost_estimated),
            cost_exact=float(usage.cost_exact),
            cost_estimated=float(usage.cost_estimated),
            unpriced_calls=int(usage.unpriced_calls),
            tokens_in=int(usage.tokens_in),
            tokens_out=int(usage.tokens_out),
        ),
        daily=[
            DailyPoint(
                date=row.date,
                runs=int(row.runs),
                failed=int(row.failed),
                cost_usd=float(row.cost_usd),
                avg_duration_ms=_ms(row.avg_ms),
            )
            for row in daily
        ],
        top_flows=[
            TopFlow(
                flow_id=row.flow_id,
                name=row.name,
                runs=int(row.runs),
                failed=int(row.failed),
                cost_usd=float(row.cost_usd),
                avg_duration_ms=_ms(row.avg_ms),
            )
            for row in top_flows
        ],
        quality=[
            QualityRow(
                flow_id=row.flow_id,
                name=row.name,
                flow_version=int(row.flow_version),
                day=row.day,
                avg_score=float(row.avg_score),
                sample_count=int(row.sample_count),
                drift_alert=bool(row.drift_alert),
            )
            for row in quality
        ],
    )


# -- How building in the editor goes -----------------------
#
# The baselines `00-OVERVIEW.md` measures the workbench against, derived
# from what the product already records rather than a separate event stream:
# draft runs (`flow_version = 0`), their lineage (`replay_scope`, 1.3), the
# `step.test` audit rows the Test step writes (1.6), and the ledger. Recorded
# before the bench ships so the change has something to be compared with.


class EditorInsights(BaseModel):
    range_days: int
    #: Draft runs of the whole flow (the slow guess-and-rerun loop).
    full_test_runs: int
    #: Real runs scoped to a step or "from here" (1.2/1.3).
    scoped_runs: int
    #: Ephemeral Test steps (1.6): not runs, counted from their audit rows.
    step_tests: int
    #: Flows created in the window that reached a succeeded draft run, and the
    #: median minutes from creation to that first green run.
    flows_created: int
    flows_green: int
    median_minutes_to_first_green: float | None
    #: Model spend while building: draft runs plus editor-side calls (Test
    #: step, code generation, the composer).
    editor_llm_cost_usd: float


_EDITOR_RUNS = (
    "SELECT"
    "   count(*) FILTER (WHERE replay_scope IS NULL) AS full_runs,"
    "   count(*) FILTER (WHERE replay_scope IS NOT NULL) AS scoped_runs"
    " FROM runs"
    " WHERE workspace_id = :ws AND flow_version = 0 AND trigger_type = 'api'"
    "   AND created_at >= now() - make_interval(days => :days)"
)

_STEP_TESTS = (
    "SELECT count(*) FROM audit_log"
    " WHERE workspace_id = :ws AND action = 'step.test'"
    "   AND created_at >= now() - make_interval(days => :days)"
)

_FIRST_GREEN = (
    "SELECT count(*) AS created,"
    "   count(first_green) AS green,"
    "   percentile_cont(0.5) WITHIN GROUP ("
    "     ORDER BY extract(epoch FROM first_green - created_at) / 60"
    "   ) AS median_minutes"
    " FROM ("
    "   SELECT f.created_at,"
    "     (SELECT min(r.completed_at) FROM runs r"
    "       WHERE r.workspace_id = f.workspace_id AND r.flow_id = f.id"
    "         AND r.flow_version = 0 AND r.status = 'succeeded') AS first_green"
    "   FROM flows f"
    "   WHERE f.workspace_id = :ws AND f.created_at >= now() - make_interval(days => :days)"
    " ) per_flow"
)

_EDITOR_SPEND = (
    "SELECT COALESCE(SUM(l.cost_usd), 0) AS cost"
    " FROM usage_ledger l"
    " LEFT JOIN runs r ON r.id = l.run_id"
    " WHERE l.workspace_id = :ws AND l.created_at >= now() - make_interval(days => :days)"
    "   AND ("
    "     (l.run_id IS NOT NULL AND r.flow_version = 0 AND r.trigger_type = 'api')"
    "     OR (l.run_id IS NULL AND split_part(l.node_id, ':', 1) IN ('steptest', 'codegen',"
    " 'composer'))"
    "   )"
)


@insights_router.get("/insights/editor")
async def editor_insights(
    ctx: WorkspaceDep,
    deps: DepsDep,
    days: int = Query(30, ge=1, le=90),
) -> EditorInsights:
    params = {"ws": ctx.workspace_id, "days": days}
    async with _tx(deps, ctx.workspace_id) as conn:
        runs = (await conn.execute(text(_EDITOR_RUNS), params)).one()
        step_tests = (await conn.execute(text(_STEP_TESTS), params)).scalar_one()
        green = (await conn.execute(text(_FIRST_GREEN), params)).one()
        spend = (await conn.execute(text(_EDITOR_SPEND), params)).scalar_one()
    return EditorInsights(
        range_days=days,
        full_test_runs=int(runs.full_runs),
        scoped_runs=int(runs.scoped_runs),
        step_tests=int(step_tests),
        flows_created=int(green.created),
        flows_green=int(green.green),
        median_minutes_to_first_green=(
            round(float(green.median_minutes), 1) if green.median_minutes is not None else None
        ),
        editor_llm_cost_usd=float(spend),
    )

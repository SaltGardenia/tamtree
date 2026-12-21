"""Budgets & usage studio surface: `/api/budgets` — the single
per-workspace monthly-limit row consumed by the kill-switch check — and
`/api/usage/summary`, a month-to-date rollup over `usage_ledger`. Engine API
 serves the same rollup to API keys as `/v1/usage/summary` (`read:usage`).

Layering: this module reads/writes only `budgets` and `usage_ledger`
via plain SQL — it never imports `tamtree_ai`, so it stays outside the
guarded try/except block in `app.py` that other AI-dependent routers use.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.models.cost_bands import cost_band_columns
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps, scope

__all__ = ["budgets_router", "usage_v1_router"]

budgets_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])
#: Lives here rather than in `v1.py` because this module already imports `v1`
#: (the `v1_evals` precedent); `app.py` mounts it beside the `/v1` router.
usage_v1_router = APIRouter(prefix="/v1")


# -- schemas ------------------------------------------------------------------


class BudgetPut(BaseModel):
    monthly_limit_usd: Decimal
    enabled: bool = True
    #: Decision 2, wired here: the share of the cap at which the workspace is
    #: warned in-app. Omitted on a PUT means "leave it alone" — the field was
    #: added after the endpoint shipped and a client that predates it must not
    #: silently reset a threshold it never knew about.
    warn_threshold_pct: int | None = None
    #: Decision 1: how many unpriced calls in a month the workspace tolerates
    #: before admission stops. 0 = never block on unpriced. Same "omit means
    #: leave alone" rule.
    unpriced_block_count: int | None = None


class BudgetOut(BaseModel):
    monthly_limit_usd: Decimal
    enabled: bool
    #: Percent of `monthly_limit_usd`; the Budgets page colours the meter and
    #: says something at this point rather than only at the hard stop.
    warn_threshold_pct: int
    #: `usage_summary.unpriced_calls` at or above this refuses new runs with
    #: 402 `unpriced_spend_blocked`. 0 = off, which is the default: the gate is
    #: retroactive (migration 0097).
    unpriced_block_count: int
    created_at: datetime
    updated_at: datetime


class BudgetEnvelope(BaseModel):
    budget: BudgetOut | None


class UsageSummaryOut(BaseModel):
    month: str
    tokens_in: int
    tokens_out: int
    #: `cost_exact + cost_estimated` — what the budget meter charges against.
    cost_usd: Decimal
    #: How much of that figure is the provider's own number, how much is a
    #: public rate card, and how many calls no rung of the ladder could price at
    #: all. A budget shown against a total that silently omits unpriced spend is
    #: the original bug wearing a different hat — see `cost_bands`.
    cost_exact: Decimal
    cost_estimated: Decimal
    unpriced_calls: int
    # Total bytes the workspace holds in the Asset Library — the
    # storage axis the `assets.storage` EntitlementGate meters against (spend
    # lives in `cost_usd`; this is a distinct dimension). All-time, not
    # month-to-date: stored bytes are a standing total, not a monthly flow.
    # Includes the trash: those bytes are still stored until the purge.
    storage_bytes: int
    # The part of `storage_bytes` in the trash — "Empty trash" frees it now.
    storage_trash_bytes: int = 0
    budget: BudgetOut | None


_BUDGET_SELECT = (
    "SELECT monthly_limit_usd, enabled, warn_threshold_pct, unpriced_block_count,"
    " created_at, updated_at"
    " FROM budgets WHERE workspace_id = :ws"
)


def _budget_out(row: Any) -> BudgetOut:
    return BudgetOut(
        monthly_limit_usd=row.monthly_limit_usd,
        enabled=row.enabled,
        warn_threshold_pct=int(row.warn_threshold_pct),
        unpriced_block_count=int(row.unpriced_block_count),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _fetch_budget(conn: AsyncConnection, workspace_id: str) -> BudgetOut | None:
    row = (await conn.execute(text(_BUDGET_SELECT), {"ws": workspace_id})).first()
    return None if row is None else _budget_out(row)


#: An operator raising the unpriced allowance is saying "I know these calls are
#: unmeasured and I accept it"; a number this large is a typo, not a policy.
_MAX_UNPRICED_ALLOWANCE = 1_000_000

#: The column defaults from migrations 0094 and 0097, restated because a
#: parameterised INSERT cannot say `DEFAULT`. They are the values a brand-new
#: budget gets when the client says nothing: warn at 80% of the cap, and do not
#: block on unpriced spend until an operator asks for it.
_DEFAULT_WARN_PCT = 80
_DEFAULT_UNPRICED_ALLOWANCE = 0


def _check_body(body: BudgetPut) -> None:
    """422 rather than a 500 from the CHECK constraints migration 0094/0097
    put on these columns — the database is the backstop, not the error message."""
    if body.monthly_limit_usd <= 0:
        raise ApiError(422, "validation_error", "monthly_limit_usd must be greater than 0")
    if body.warn_threshold_pct is not None and not 1 <= body.warn_threshold_pct <= 100:
        raise ApiError(422, "validation_error", "warn_threshold_pct must be between 1 and 100")
    if body.unpriced_block_count is not None and not (
        0 <= body.unpriced_block_count <= _MAX_UNPRICED_ALLOWANCE
    ):
        raise ApiError(
            422,
            "validation_error",
            f"unpriced_block_count must be between 0 and {_MAX_UNPRICED_ALLOWANCE}",
        )


# -- routes ---------------------------------------------------------------


@budgets_router.get("/budgets")
async def get_budget(ctx: WorkspaceDep, deps: DepsDep) -> BudgetEnvelope:
    async with _tx(deps, ctx.workspace_id) as conn:
        budget = await _fetch_budget(conn, ctx.workspace_id)
    return BudgetEnvelope(budget=budget)


@budgets_router.put("/budgets")
async def put_budget(body: BudgetPut, ctx: WorkspaceDep, deps: DepsDep) -> BudgetEnvelope:
    _check_body(body)
    async with _tx(deps, ctx.workspace_id) as conn:
        # COALESCE on the omitted fields, both halves: on INSERT a NULL falls
        # back to the column default, and on UPDATE to the row's current value.
        # That is what makes a pre-existing client's two-field PUT a no-op for
        # the two fields it has never heard of.
        #
        # The CASTs are load-bearing. Each placeholder appears twice, and the
        # two COALESCEs would otherwise deduce different types for it — integer
        # against the literal default, smallint against `warn_threshold_pct` —
        # which is an "inconsistent types deduced for parameter" error, not a
        # silent coercion. Pinning the parameter to integer leaves one assignment
        # cast into the smallint column, which Postgres does implicitly.
        await conn.execute(
            text(
                "INSERT INTO budgets (workspace_id, monthly_limit_usd, enabled,"
                " warn_threshold_pct, unpriced_block_count)"
                " VALUES (:ws, :limit, :enabled,"
                f" COALESCE(CAST(:warn AS integer), {_DEFAULT_WARN_PCT}),"
                f" COALESCE(CAST(:unpriced AS integer), {_DEFAULT_UNPRICED_ALLOWANCE}))"
                " ON CONFLICT (workspace_id) DO UPDATE SET"
                " monthly_limit_usd = EXCLUDED.monthly_limit_usd,"
                " enabled = EXCLUDED.enabled,"
                " warn_threshold_pct ="
                " COALESCE(CAST(:warn AS integer), budgets.warn_threshold_pct),"
                " unpriced_block_count ="
                " COALESCE(CAST(:unpriced AS integer), budgets.unpriced_block_count),"
                " updated_at = now()"
            ),
            {
                "ws": ctx.workspace_id,
                "limit": body.monthly_limit_usd,
                "enabled": body.enabled,
                "warn": body.warn_threshold_pct,
                "unpriced": body.unpriced_block_count,
            },
        )
        budget = await _fetch_budget(conn, ctx.workspace_id)
    if budget is None:
        raise ApiError(500, "internal", "budget upsert failed")
    return BudgetEnvelope(budget=budget)


@budgets_router.delete("/budgets", status_code=204)
async def delete_budget(ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(
            text("DELETE FROM budgets WHERE workspace_id = :ws"), {"ws": ctx.workspace_id}
        )
    return Response(status_code=204)


async def _usage_summary(deps: V1Deps, workspace_id: str) -> UsageSummaryOut:
    """The month-to-date rollup both surfaces serve. The three cost bands go
    out intact on `/v1` too: an app that bills or throttles on this number
    must be able to tell an invoice from an estimate from an admission of
    ignorance (`cost_bands`)."""
    async with _tx(deps, workspace_id) as conn:
        totals = (
            await conn.execute(
                text(
                    "SELECT COALESCE(SUM(tokens_in), 0) AS tokens_in,"
                    " COALESCE(SUM(tokens_out), 0) AS tokens_out,"
                    f" {cost_band_columns()}"
                    " FROM usage_ledger"
                    " WHERE workspace_id = :ws"
                    " AND created_at >= date_trunc('month', now())"
                ),
                {"ws": workspace_id},
            )
        ).one()
        month = (
            await conn.execute(text("SELECT to_char(date_trunc('month', now()), 'YYYY-MM') AS m"))
        ).scalar_one()
        # trash-aware: the meter counts trashed bytes too, and says how many.
        storage = (
            await conn.execute(
                text(
                    "SELECT COALESCE(SUM(size_bytes), 0) AS b,"
                    " COALESCE(SUM(size_bytes) FILTER (WHERE deleted_at IS NOT NULL), 0) AS trash"
                    " FROM assets WHERE workspace_id = :ws"
                ),
                {"ws": workspace_id},
            )
        ).one()
        budget = await _fetch_budget(conn, workspace_id)
    return UsageSummaryOut(
        month=str(month),
        tokens_in=int(totals.tokens_in),
        tokens_out=int(totals.tokens_out),
        cost_usd=totals.cost_exact + totals.cost_estimated,
        cost_exact=totals.cost_exact,
        cost_estimated=totals.cost_estimated,
        unpriced_calls=int(totals.unpriced_calls),
        storage_bytes=int(storage.b),
        storage_trash_bytes=int(storage.trash),
        budget=budget,
    )


@budgets_router.get("/usage/summary")
async def usage_summary(ctx: WorkspaceDep, deps: DepsDep) -> UsageSummaryOut:
    return await _usage_summary(deps, ctx.workspace_id)


@usage_v1_router.get("/usage/summary", dependencies=[scope("read:usage")])
async def usage_summary_v1(deps: DepsDep) -> UsageSummaryOut:
    """What this workspace has spent this month. The run
    rollup answers "what did this run cost"; this answers "what has this
    customer spent", the question a portal that bills or throttles asks."""
    return await _usage_summary(deps, deps.workspace_id)

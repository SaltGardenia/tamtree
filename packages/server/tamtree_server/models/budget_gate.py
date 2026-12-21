"""The one definition of what a workspace budget blocks on.

Until now the kill-switch predicate existed twice — `v1.budget_exceeded_conn`
for admission surfaces and `PostgresRunStore.budget_exceeded` for the in-flight
kill switch — as two hand-copied SQL strings that happened to agree. Decision 1
adds a second reason to refuse, and two copies of a two-clause policy is how a
run gets blocked on one path and admitted on another. So the policy moves here,
a leaf module both sides may import (`v1` imports `runstore`, so the shared
piece cannot live in either).

Two reasons, in the order they are checked:

**`budget_exceeded`** — month-to-date `usage_ledger` spend has reached
`monthly_limit_usd`. Unchanged, and checked first: a workspace that is simply
out of money should be told that, not told about pricing.

**`unpriced_spend_blocked`** — decision 1. `cost_usd` is NULL for a call no rung
of the pricing ladder could price, NULL sums to nothing, and so an unpriced
model is *free to run against a cap*. That is the original bug
standing in the one place where it spends real money. Above
`budgets.unpriced_block_count` such calls in the month, admission stops and says
so. The allowance defaults to 0 — off — because the gate is retroactive; see
migration 0097.

The count uses `cost_bands.UNPRICED_PREDICATE` (frozen into the totals trigger;
`test_usage_month_totals` checks they agree), so the number in the refusal is
the same number the Budgets page, the dashboard and `/settings/pricing` show. A
gate that counts differently from the screen sending you to fix it is worse than
no gate.

The check runs at the step boundary and at admission, so a single expensive step
can still overshoot: read a cap as "± one step", which is what
`https://docs.tamtree.io/user-guide/models/model-prices/` tells operators.
"""

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

__all__ = [
    "BUDGET_EXCEEDED_CODE",
    "BUDGET_EXCEEDED_MESSAGE",
    "UNPRICED_BLOCKED_CODE",
    "BudgetBlock",
    "budget_block",
]

BUDGET_EXCEEDED_CODE = "budget_exceeded"
BUDGET_EXCEEDED_MESSAGE = "the workspace's monthly budget is spent — new runs are rejected"

UNPRICED_BLOCKED_CODE = "unpriced_spend_blocked"


@dataclass(frozen=True)
class BudgetBlock:
    """Why the budget refuses this run. `code` is the wire code every admission
    surface reports; `message` is the plain-language half."""

    code: str
    message: str


def unpriced_blocked_message(calls: int) -> str:
    return (
        f"{calls} model {'call' if calls == 1 else 'calls'} this month could not be priced,"
        " so their spend cannot be capped — add a price row for those models,"
        " or raise the workspace's unpriced allowance"
    )


#: One row for the workspace's enabled budget, or none at all.
#:
#: Spend and the unpriced count come from
#: `usage_month_totals`, which a trigger on `usage_ledger` keeps in the
#: inserting transaction (migration 1795400000). This used to sum the month's
#: ledger rows, on every admission and every step boundary, so a busy workspace
#: scanned more rows each day of the month. The month is the UTC calendar month,
#: the ledger partitions' grain; on a UTC server (the default) it is the same
#: window `usage_summary` reports. A workspace with no ledger rows this month
#: has no totals row, hence the outer join.
_STATUS_SQL = (
    "SELECT b.monthly_limit_usd, b.unpriced_block_count,"
    " COALESCE(t.spend_usd, 0) AS spend,"
    " COALESCE(t.unpriced_calls, 0) AS unpriced_calls"
    " FROM budgets b"
    " LEFT JOIN usage_month_totals t ON t.workspace_id = b.workspace_id"
    "  AND t.month = (date_trunc('month', now() AT TIME ZONE 'UTC'))::date"
    " WHERE b.workspace_id = :ws AND b.enabled"
)


async def budget_block(conn: AsyncConnection, workspace_id: str) -> BudgetBlock | None:
    """The workspace's budget refusal, or `None` to admit.

    Runs in the caller's transaction — admission surfaces need it inside the
    same transaction as their `runs` INSERT, so the RLS context must already be
    set. A workspace with no budget row, or a disabled one, is never blocked.
    """
    row = (await conn.execute(text(_STATUS_SQL), {"ws": workspace_id})).first()
    if row is None:
        return None
    if row.monthly_limit_usd <= row.spend:
        return BudgetBlock(BUDGET_EXCEEDED_CODE, BUDGET_EXCEEDED_MESSAGE)
    allowance = int(row.unpriced_block_count)
    unpriced = int(row.unpriced_calls)
    if allowance > 0 and unpriced >= allowance:
        return BudgetBlock(UNPRICED_BLOCKED_CODE, unpriced_blocked_message(unpriced))
    return None

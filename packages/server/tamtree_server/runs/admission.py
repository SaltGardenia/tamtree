"""The budget and concurrency gates every run admission passes.

Split out of `v1` so the webhook can admit a run without importing the
`/v1` surface. `v1` re-exports all three.
"""

from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.models.budget_gate import budget_block
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.runs.concurrency import (
    CONCURRENCY_LIMIT_CODE,
    CONCURRENCY_LIMIT_MESSAGE,
    concurrency_exceeded,
)

__all__ = ["budget_exceeded_conn", "check_budget", "check_concurrency"]


async def budget_exceeded_conn(conn: AsyncConnection, workspace_id: str) -> bool:
    """Kill-switch predicate shared by every admission surface: True once
    the workspace's enabled budget refuses the run — month-to-date spend has
    reached the cap, or decision 1's unpriced allowance is used up. Runs in the
    caller's workspace-scoped transaction (unlike the
    `PostgresRunStore.budget_exceeded` method, which opens its own) so an
    admission can gate inside the same transaction as its `runs` INSERT.

    Callers that report *why* should use `budget_gate.budget_block` directly —
    the two refusals send the operator to different places."""
    return await budget_block(conn, workspace_id) is not None


async def check_budget(conn: AsyncConnection, workspace_id: str) -> None:
    """Budget gate: once month-to-date `usage_ledger` spend
    reaches the workspace's enabled budget, new runs are rejected with 402
    `budget_exceeded` — or with 402 `unpriced_spend_blocked` when the month's
    unpriced calls have used up the workspace's allowance (decision 1: spend
    that cannot be measured cannot be capped). Runs inside the caller's
    workspace-scoped transaction. In-flight runs are cancelled by the
    workflow-side kill-switch instead."""
    block = await budget_block(conn, workspace_id)
    if block is not None:
        raise ApiError(402, block.code, block.message)


async def check_concurrency(conn: AsyncConnection, workspace_id: str) -> None:
    """Concurrent-run quota: admission counts the workspace's
    live (`queued`/`running`) runs under a per-workspace advisory lock and
    rejects new runs at the cap with 429 `too_many_concurrent_runs`. Must run
    inside the same transaction as the `runs` INSERT (the advisory lock is
    transaction-scoped — that is what makes two admits at cap-1 serialize).
    In-flight runs are untouched; a run reaching a terminal status frees its
    slot (the terminal transition IS the decrement)."""
    if await concurrency_exceeded(conn, workspace_id):
        raise ApiError(429, CONCURRENCY_LIMIT_CODE, CONCURRENCY_LIMIT_MESSAGE)

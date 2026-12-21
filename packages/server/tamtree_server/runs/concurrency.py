"""Part A — per-workspace concurrent-run quota (tenant readiness).

Counting is DB source of truth: the `runs` table already holds every
in-flight run (`status IN ('queued', 'running')`) and the engine's terminal
transition IS the decrement — already idempotent under Temporal retries.
Admission counts live runs under a per-workspace, transaction-scoped
advisory lock taken inside the same transaction as the `runs` INSERT, so
two concurrent admits at cap-1 serialize and exactly one passes. No gauge,
no leak, no reconciliation sweep.

Cap resolution (per admit — never cached): `workspaces.max_concurrent_runs`
(0038); NULL falls back to `TAMTREE_DEFAULT_MAX_CONCURRENT_RUNS`; NULL / 0 /
unset all mean unlimited.

Refusal semantics mirror the budget kill-switch: HTTP-facing surfaces
reject with 429 `too_many_concurrent_runs` (`v1.check_concurrency`);
engine-fired surfaces skip the fire and leave a denied
`run.concurrency_skip` audit row instead.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.platform.settings import current_settings

__all__ = ["CONCURRENCY_LIMIT_CODE", "CONCURRENCY_LIMIT_MESSAGE", "concurrency_exceeded"]

CONCURRENCY_LIMIT_CODE = "too_many_concurrent_runs"
CONCURRENCY_LIMIT_MESSAGE = (
    "the workspace has reached its concurrent-run limit — try again when a run finishes"
)


async def concurrency_exceeded(conn: AsyncConnection, workspace_id: str) -> bool:
    """True when the workspace is at (or over) its concurrent-run cap.

    Must run inside the admission transaction, after the RLS context is set
    and before the `runs` INSERT: `pg_advisory_xact_lock` serializes this
    workspace's admissions until the INSERT commits, closing the
    read-committed race where two admits at cap-1 both count cap-1. The lock
    is keyed off the workspace id (`hashtext`) so tenants never contend with
    each other, and releases automatically at transaction end.
    """
    row = (
        await conn.execute(
            text("SELECT max_concurrent_runs FROM workspaces WHERE id = :ws"),
            {"ws": workspace_id},
        )
    ).first()
    cap: int | None
    if row is not None and row.max_concurrent_runs is not None:
        cap = int(row.max_concurrent_runs) or None  # explicit 0 = unlimited
    else:
        cap = current_settings().default_max_concurrent_runs_effective()  # Per admission
    if cap is None:
        return False
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"runq:{workspace_id}"},
    )
    live = (
        await conn.execute(
            text(
                "SELECT count(*) FROM runs"
                " WHERE workspace_id = :ws AND status IN ('queued', 'running')"
            ),
            {"ws": workspace_id},
        )
    ).scalar_one()
    return int(live) >= cap

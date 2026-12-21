"""Keep the monthly partitions ahead of the clock.

The five `PARTITION BY RANGE (created_at)` tables were each born with the
current and next month pre-created, and each migration deferred the rest to
"the tamtree-system partition workflow". This module is the DB half of that
workflow: `PartitionMaintenanceWorkflow` ticks daily, the activity calls
`ensure_partitions`, and every month that should exist does.

The DDL itself belongs to the table owner, so this store never issues
`CREATE TABLE` — it calls the `tamtree_ensure_partition` `SECURITY DEFINER`
function that migration 0059 grants the worker's `tamtree_engine` login, and
which allowlists these same five parents. Missing an insert's partition is a
hard failure (Postgres rejects the row), so the tick is deliberately cheap
enough to run daily rather than clever enough to run monthly.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

__all__ = ["PARTITIONED_TABLES", "PgPartitionMaintainer", "month_windows"]

logger = logging.getLogger("tamtree.partitions")

# Every month-partitioned table, in migration order of birth:
# `run_steps` (0002), `usage_ledger` (0010), `guardrail_events` (0022),
# `online_eval_samples` (0028), `run_events` (0056). Sorted so the tick's
# statement order is stable. Keep in sync with 0059's allowlist.
PARTITIONED_TABLES = (
    "guardrail_events",
    "online_eval_samples",
    "run_events",
    "run_steps",
    "usage_ledger",
)

# How far ahead a tick keeps partitions. Two months means an installation
# whose worker (or whole box) is down for the rest of a month still has the
# next one waiting when it comes back.
DEFAULT_MONTHS_AHEAD = 2


def month_windows(now: datetime, months_ahead: int) -> list[tuple[datetime, datetime]]:
    """`[start, end)` bounds for the current month and the next `months_ahead`,
    UTC — the grain and the boundaries every migration used.

    The current month is included on purpose: it is normally a no-op, but it
    is also the one partition a fresh restore or a hand-dropped month is
    missing, and the tick that notices costs one `to_regclass` lookup.
    """
    windows: list[tuple[datetime, datetime]] = []
    year, month = now.year, now.month
    for _ in range(months_ahead + 1):
        next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
        windows.append(
            (
                datetime(year, month, 1, tzinfo=UTC),
                datetime(next_year, next_month, 1, tzinfo=UTC),
            )
        )
        year, month = next_year, next_month
    return windows


class PgPartitionMaintainer:
    """`PartitionMaintainer` seam (style), running on the worker's
    `tamtree_engine` login via the 0059 function.

    One transaction per tick: the months are independent, but a partial tick
    that half-succeeded and then raised would be retried by the activity
    anyway, and creating them together keeps `created` an honest count of what
    this tick added.
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def ensure_partitions(
        self, *, now: datetime, months_ahead: int = DEFAULT_MONTHS_AHEAD
    ) -> int:
        """Create whatever monthly partition is missing across the
        tables, returning how many this tick actually created (0 on a
        steady-state box — the expected result almost every day)."""
        created = 0
        async with self._engine.begin() as conn:
            for start, end in month_windows(now, months_ahead):
                for table in PARTITIONED_TABLES:
                    made = await conn.scalar(
                        text("SELECT tamtree_ensure_partition(:parent, :start, :end)"),
                        {"parent": table, "start": start, "end": end},
                    )
                    if made:
                        created += 1
                        logger.info("created partition %s_%s", table, start.strftime("%Y%m"))
        return created

    async def reconcile_usage_month_totals(self) -> int:
        """`tamtree_reconcile_usage_month_totals()` (migration 1795400000),
        a `SECURITY DEFINER` function granted to the worker's login: re-sum the
        current and previous month's ledger per workspace and correct the
        budget gate's totals. Returns how many it corrected."""
        async with self._engine.begin() as conn:
            corrected = await conn.scalar(text("SELECT tamtree_reconcile_usage_month_totals()"))
        return int(corrected or 0)

    async def sweep_idempotency_keys(self, *, max_rows: int) -> int:
        """`tamtree_sweep_idempotency_keys(max_rows)` (migration 1795800000),
        granted to the worker's login like the reconciles: delete expired
        idempotency keys. Returns how many it deleted."""
        async with self._engine.begin() as conn:
            deleted = await conn.scalar(
                text("SELECT tamtree_sweep_idempotency_keys(:n)"), {"n": max_rows}
            )
        return int(deleted or 0)

    async def reconcile_flow_run_days(self, *, days: int) -> int:
        """`tamtree_reconcile_flow_run_days(days)` (migration 1795500000),
        granted to the worker's login like the month totals: recompute the last
        `days` UTC days of the listings' run rollup and correct any row that
        differs. Returns how many it corrected."""
        async with self._engine.begin() as conn:
            corrected = await conn.scalar(
                text("SELECT tamtree_reconcile_flow_run_days(:days)"), {"days": days}
            )
        return int(corrected or 0)

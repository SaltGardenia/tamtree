"""`error_reports` persistence — the `ErrorReporter` seam, on Postgres.

The activity error boundary calls this once per captured failure, *before* it
sanitizes and re-raises. That ordering is the whole point: what the tenant is
spared is on file the moment they are spared it.

Two properties this module owes the boundary:

- **It never raises at the caller.** A report that cannot be written must not
  turn one failed run into two. The boundary's fallback logs the identical
  payload, so the ref still resolves — see `activities/boundary.py::_report`.
- **It writes outside any caller transaction.** The failure being reported may
  well have poisoned the caller's transaction (the motivating incident was a
  `ProgrammingError` mid-statement); a report that shares that transaction is
  a report that rolls back with it.

No RLS context is set: `error_reports` has no tenant policy by design (see
migration 0083), and the worker role holds INSERT and nothing else.

`PostgresErrorReportReader` is the other half: what an `ERR-` reference
resolves to, for the operator holding the owner connection. It is separate from
the reporter rather than a method on it precisely because the two halves run as
different roles — the capture path could not read its own writes if it tried.
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import ErrorReport

__all__ = ["PostgresErrorReportReader", "PostgresErrorReporter", "StoredErrorReport"]

logger = logging.getLogger(__name__)

_INSERT = text(
    "INSERT INTO error_reports"
    " (ref, code, category, workspace_id, run_id, activity, attempt,"
    "  exception_class, message, traceback, context)"
    " VALUES (:ref, :code, :category, CAST(:workspace_id AS uuid),"
    "  CAST(:run_id AS uuid), :activity, :attempt, :exception_class,"
    "  :message, :traceback, CAST(:context AS jsonb))"
    # An activity attempt can be redelivered after the insert committed
    # (at-least-once): the same ref then arrives twice and the second is a
    # no-op, not a crash. No conflict *target* — naming `(ref)` makes Postgres
    # read the index to infer it, which needs SELECT, and the whole point of
    # this table is that the worker cannot read a traceback back.
    " ON CONFLICT DO NOTHING"
)


def _uuid_or_none(value: str | None) -> str | None:
    """Coordinates are best-effort context, not keys. A payload whose
    `run_id` is a test string rather than a uuid must still produce a report —
    dropping the column beats dropping the row."""
    if not value:
        return None
    try:
        from uuid import UUID

        return str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


_PURGE = text(
    "DELETE FROM error_reports WHERE ref IN ("
    "  SELECT ref FROM error_reports WHERE created_at < :cutoff LIMIT :limit"
    ")"
)

#: Bound on one sweep tick. The cutoff is absolute, so a backlog simply drains
#: over several days instead of holding one long transaction.
_PURGE_LIMIT = 50_000


class PostgresErrorReporter:
    """`ErrorReporter` on the worker's engine connection."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def purge_expired(self, *, now: datetime, retention_days: int) -> int:
        """Daily sweep: drop reports past the retention window."""
        cutoff = now - timedelta(days=max(retention_days, 1))
        async with self._engine.begin() as conn:
            result = await conn.execute(_PURGE, {"cutoff": cutoff, "limit": _PURGE_LIMIT})
        return int(result.rowcount or 0)

    async def report(self, report: ErrorReport) -> None:
        params: dict[str, Any] = {
            "ref": report.ref,
            "code": report.code,
            "category": report.category,
            "workspace_id": _uuid_or_none(report.workspace_id),
            "run_id": _uuid_or_none(report.run_id),
            "activity": report.activity,
            "attempt": report.attempt,
            "exception_class": report.exception_class,
            "message": report.message,
            "traceback": report.traceback,
            "context": json.dumps(report.context, default=str),
        }
        async with self._engine.begin() as conn:
            await conn.execute(_INSERT, params)


class StoredErrorReport(ErrorReport):
    """A captured report as it comes back out — the written payload plus when
    it was written, which only the row knows."""

    created_at: datetime


_ERROR_REPORT_SELECT = (
    "SELECT ref, code, category, workspace_id::text AS workspace_id,"
    " run_id::text AS run_id, activity, attempt, exception_class, message,"
    " traceback, context, created_at FROM error_reports"
)


def _stored(row: Any) -> StoredErrorReport:
    return StoredErrorReport.model_validate(row._mapping)


class PostgresErrorReportReader:
    """The read side — what an `ERR-` reference resolves to.

    **Owner connection only.** No runtime role holds SELECT on `error_reports`
    (migration 0083), so this is not a seam a request path can be handed by
    accident: the two callers are `tamtree errors` (an operator's shell) and
    the dev-mode join, which the API wires *only* when
    `TAMTREE_SHOW_ERROR_DETAILS` is set. Handing it the `tamtree_app` engine
    does not leak a traceback — it raises `permission denied`.
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def get(self, ref: str) -> StoredErrorReport | None:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(text(f"{_ERROR_REPORT_SELECT} WHERE ref = :ref"), {"ref": ref})
            ).first()
        return _stored(row) if row is not None else None

    async def for_run(self, run_id: str, *, ref: str | None = None) -> StoredErrorReport | None:
        """The report behind one run's failure banner.

        Preferring the banner's own `ref` matters when a transient flapped: the
        run row names the attempt that ended it, while the table holds every
        attempt. Without a ref (a pre-taxonomy row, or a failure recorded
        before the boundary shipped) the newest capture for the run is the best
        answer available, and beats showing nothing.
        """
        if _uuid_or_none(run_id) is None:
            return None
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        f"{_ERROR_REPORT_SELECT} WHERE ref = :ref OR run_id = CAST(:run AS uuid)"
                        # `ref = :ref` is NULL — not true — when no ref was
                        # passed, so this orders an exact match first and
                        # otherwise falls through to the newest attempt.
                        " ORDER BY (ref = :ref) DESC NULLS LAST, created_at DESC LIMIT 1"
                    ),
                    {"ref": ref, "run": run_id},
                )
            ).first()
        return _stored(row) if row is not None else None

    async def search(
        self,
        *,
        workspace_id: str | None = None,
        run_id: str | None = None,
        category: str | None = None,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[StoredErrorReport]:
        """Triage, newest first. The filters are exactly the two indexes
        migration 0083 built — `(run_id, created_at)` and
        `(workspace_id, category, created_at)` — so a triage query never
        sequential-scans a table that grows with every retried attempt."""
        where: list[str] = []
        params: dict[str, Any] = {"limit": max(1, min(limit, 500))}
        if workspace_id is not None:
            where.append("workspace_id = CAST(:ws AS uuid)")
            params["ws"] = workspace_id
        if run_id is not None:
            where.append("run_id = CAST(:run AS uuid)")
            params["run"] = run_id
        if category is not None:
            where.append("category = :category")
            params["category"] = category
        if since is not None:
            where.append("created_at >= :since")
            params["since"] = since
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(f"{_ERROR_REPORT_SELECT}{clause} ORDER BY created_at DESC LIMIT :limit"),
                    params,
                )
            ).all()
        return [_stored(row) for row in rows]

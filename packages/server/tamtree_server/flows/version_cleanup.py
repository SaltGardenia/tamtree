"""Deleting published versions together with their runs.

Throwaway versions — published only to watch a schedule fire, or blocked by a
gate — used to stay in Version history for good. This deletes chosen versions
and every run they made, completely (`run_cascade`, privacy erase's own
cascade), and their finished eval runs. There is no hide or archive: a version
is kept or it is gone (settled 2026-10-25).

Each version asked for is judged on its own. A refused one says why, and the
rest still go:

* **live** — the flow is running it;
* **the newest version** — publish numbers the next one `max(version) + 1`,
  so keeping the newest is what keeps a deleted number from being handed out
  again (it is pinned as Latest in the history anyway);
* **the newest published version** — what a republish falls back to;
* **its gate is still running** (`pending_gate`);
* **an eval or gate run on it is still running** — finished ones are deleted
  with it (settled 2026-10-25), unfinished ones would land on nothing;
* **a run of it has not finished** — a run waiting on an approval or a timer
  is a workflow somewhere that would wake up to no run.

Runs saved as test cases do not block: a case keeps its own copy of the data.
A child step pinning a version does not exist yet; when it does it is a
refusal here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import TERMINAL_STATUSES

from tamtree_server.runs.cascade import RunsDeleted, delete_runs


@dataclass(frozen=True)
class VersionCleanupPlan:
    """What a delete of these versions would do, before it does it."""

    deletable: list[int] = field(default_factory=list)
    #: version -> why it stays, in a sentence the editor shows as is.
    refused: dict[int, str] = field(default_factory=dict)
    run_ids: list[str] = field(default_factory=list)
    first_run_at: datetime | None = None
    last_run_at: datetime | None = None
    eval_runs: int = 0


async def plan_version_cleanup(
    conn: AsyncConnection, *, flow_id: str, versions: list[int]
) -> VersionCleanupPlan:
    """Judge each asked-for version, and gather the runs the deletable ones
    made. Reads only; the caller holds the flow row lock (`FOR UPDATE`) so a
    publish cannot slip a newer version in between this and the delete."""
    asked = sorted(set(versions), reverse=True)
    params: dict[str, Any] = {"fid": flow_id, "vs": asked}
    rows = {
        row.version: row
        for row in (
            await conn.execute(
                text(
                    "SELECT v.version, v.status, (v.id = f.active_version_id) AS active"
                    " FROM flow_versions v JOIN flows f ON f.id = v.flow_id"
                    " WHERE v.flow_id = :fid AND v.version = ANY(:vs)"
                ),
                params,
            )
        ).all()
    }
    newest, newest_published = (
        await conn.execute(
            text(
                "SELECT max(version),"
                " max(version) FILTER (WHERE status IN ('published', 'archived'))"
                " FROM flow_versions WHERE flow_id = :fid"
            ),
            params,
        )
    ).one()
    evals_running = {
        int(row.flow_version)
        for row in (
            await conn.execute(
                text(
                    "SELECT DISTINCT flow_version FROM eval_runs"
                    " WHERE flow_id = :fid AND flow_version = ANY(:vs)"
                    " AND status IN ('queued', 'running')"
                ),
                params,
            )
        ).all()
    }
    runs_going = {
        int(row.flow_version)
        for row in (
            await conn.execute(
                text(
                    "SELECT DISTINCT flow_version FROM runs"
                    " WHERE flow_id = :fid AND flow_version = ANY(:vs)"
                    " AND status::text <> ALL(:terminal)"
                ),
                {**params, "terminal": sorted(TERMINAL_STATUSES)},
            )
        ).all()
    }

    deletable: list[int] = []
    refused: dict[int, str] = {}
    for version in asked:
        row = rows.get(version)
        if row is None:
            refused[version] = f"there is no v{version}"
        elif row.active:
            refused[version] = "it is live"
        elif version == newest:
            refused[version] = "it is the newest version, so its number stays taken"
        elif version == newest_published:
            refused[version] = "it is the newest published version"
        elif row.status == "pending_gate":
            refused[version] = "its gate is still running"
        elif version in evals_running:
            refused[version] = "a test run on it is still running"
        elif version in runs_going:
            refused[version] = "a run of it hasn't finished"
        else:
            deletable.append(version)

    if not deletable:
        return VersionCleanupPlan(refused=refused)
    found = (
        await conn.execute(
            text(
                "SELECT id, created_at FROM runs"
                " WHERE flow_id = :fid AND flow_version = ANY(:vs) ORDER BY created_at"
            ),
            {"fid": flow_id, "vs": deletable},
        )
    ).all()
    eval_runs = (
        await conn.execute(
            text("SELECT count(*) FROM eval_runs WHERE flow_id = :fid AND flow_version = ANY(:vs)"),
            {"fid": flow_id, "vs": deletable},
        )
    ).scalar_one()
    return VersionCleanupPlan(
        deletable=deletable,
        refused=refused,
        run_ids=[str(row.id) for row in found],
        first_run_at=found[0].created_at if found else None,
        last_run_at=found[-1].created_at if found else None,
        eval_runs=int(eval_runs),
    )


async def apply_version_cleanup(
    conn: AsyncConnection, *, flow_id: str, plan: VersionCleanupPlan
) -> RunsDeleted:
    """Delete what `plan` found deletable, in the caller's transaction: the
    runs first (their trace, assets and payload rows with them), then the
    finished eval runs on those versions, then the versions."""
    if not plan.deletable:
        return RunsDeleted()
    deleted = await delete_runs(conn, plan.run_ids)
    params = {"fid": flow_id, "vs": plan.deletable}
    await conn.execute(
        text("DELETE FROM eval_runs WHERE flow_id = :fid AND flow_version = ANY(:vs)"), params
    )
    await conn.execute(
        text("DELETE FROM flow_versions WHERE flow_id = :fid AND version = ANY(:vs)"), params
    )
    return deleted

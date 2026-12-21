"""Deleting runs completely — the one cascade that privacy erase and
version cleanup share, so neither can leave behind what
the other knows to remove.

`runs` cascades its own children by FK (`run_steps`, `feedback`, cost rows,
online-eval samples, callbacks, resume tokens). Three things do not, and are
deleted here explicitly:

* `run_events` FKs `workspaces`, not `runs` (it is partitioned on
  `created_at`), so a run's trace survives a runs delete unless removed first.
* `assets` FKs only `workspaces`; a run's generated assets carry
  `created_by_run_id` and would outlive it. They are trashed, then purged:
  the engine role (the studio API's) may only delete a trashed asset
  (`engine_purges_trash_only`, a restrictive policy that would otherwise
  skip live rows *silently*). Their storage keys come back so the bytes can
  be reclaimed after commit.
* `digest_items` a run released name it in `released_run_id`, with no FK.

The stored payloads (inputs, outputs, captured bodies) live under the run's
object prefix and are swept by `reclaim_run_objects` after the transaction
commits: row before object, so a failed sweep leaves at most an orphaned
object for `gc_orphan_objects`, never a row pointing at absent bytes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True)
class RunsDeleted:
    runs: int = 0
    trace_events: int = 0
    #: Object-store prefixes of the deleted assets, for `reclaim_run_objects`.
    asset_storage_keys: list[str] = field(default_factory=list)


async def delete_runs(conn: AsyncConnection, run_ids: list[str]) -> RunsDeleted:
    """Delete these runs and everything that hangs off them, in the caller's
    transaction. Order matters: the trace and the assets are found by run id,
    so they go before (or regardless of) the run rows."""
    if not run_ids:
        return RunsDeleted()
    params = {"rids": run_ids}
    trace_events = (
        await conn.execute(
            text("DELETE FROM run_events WHERE run_id = ANY(CAST(:rids AS uuid[]))"), params
        )
    ).rowcount
    await conn.execute(
        text("DELETE FROM digest_items WHERE released_run_id = ANY(CAST(:rids AS uuid[]))"),
        params,
    )
    # Trash, then purge (see the module docstring); already-trashed ones go too.
    await conn.execute(
        text(
            "UPDATE assets SET deleted_at = now()"
            " WHERE created_by_run_id = ANY(CAST(:rids AS uuid[])) AND deleted_at IS NULL"
        ),
        params,
    )
    asset_storage_keys = [
        str(row.storage_key)
        for row in (
            await conn.execute(
                text(
                    "DELETE FROM assets WHERE created_by_run_id = ANY(CAST(:rids AS uuid[]))"
                    " RETURNING storage_key"
                ),
                params,
            )
        ).all()
    ]
    runs = (  # cascades run_steps and the rest (see the module docstring)
        await conn.execute(text("DELETE FROM runs WHERE id = ANY(CAST(:rids AS uuid[]))"), params)
    ).rowcount
    return RunsDeleted(runs=runs, trace_events=trace_events, asset_storage_keys=asset_storage_keys)


async def reclaim_run_objects(
    object_store: Any, workspace_id: str, run_ids: list[str], asset_storage_keys: list[str]
) -> None:
    """After commit: the deleted runs' stored payloads and their assets' bytes.
    Idempotent, so a retry after a partial failure is safe."""
    if object_store is None:
        return
    for run_id in run_ids:
        await object_store.delete_prefix(f"ws/{workspace_id}/runs/{run_id}/")
    # The asset layout is a per-asset prefix (`ws/{ws}/assets/{id}`) with the
    # content under it, so delete_prefix clears it.
    for storage_key in asset_storage_keys:
        await object_store.delete_prefix(storage_key)

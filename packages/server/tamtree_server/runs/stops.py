"""Who stopped a run (`runs.stopped_by`, migration `1796300000`).

A person or API key that asks for a stop is written by the cancel route; the
engine's own stops are attributed by the run store when it finalizes the run
as `cancelled`. Either way the first one recorded is kept.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

__all__ = ["ENGINE_STOPS", "claim_stop"]

#: `runs.stopped_by` for a cancel the engine made itself, keyed by the
#: `cancel_reason` finalize writes into `runs.error.message`
#: (`FinalizeRunInput`): the budget kill-switch or cost cap, and a chat turn a
#: newer message superseded.
ENGINE_STOPS = {"budget_exceeded": "budget", "superseded": "system"}


async def claim_stop(conn: AsyncConnection, run_id: str, principal: str) -> Any:
    """Record `principal` as the run's stopper (unless one already is) and
    return the run's `id, status, conversation_id`, or None when RLS shows no
    such run.

    Inside the cancel route's transaction: a refusal it raises afterwards (a
    finished run, an execution already gone) rolls the write back, so only a
    stop that was asked for stays recorded.
    """
    return (
        await conn.execute(
            text(
                "UPDATE runs SET stopped_by = COALESCE(stopped_by, :who) WHERE id = :id"
                " RETURNING id, status, conversation_id"
            ),
            {"id": run_id, "who": principal[:200]},
        )
    ).first()

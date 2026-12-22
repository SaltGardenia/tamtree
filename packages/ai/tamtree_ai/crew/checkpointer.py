"""`TenantCheckpointer` — the ONLY path any Tamtree code takes to the
thread store. Wraps `AsyncPostgresSaver` configured against the
dedicated `threads` schema (part 1 of the carve-out: the connection's
`search_path` points at `threads`, owned by role `tamtree_threads` and
granted only to ai-workers).

Raw `PostgresSaver` use is prohibited anywhere else in the tree: thread ids
are DERIVED from the tenant here, so a leaked/guessed `conversation_id`
can never address another workspace's thread.
"""

from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import AsyncConnectionPool

__all__ = ["TenantCheckpointer"]

# H-5b: the last `keep_last` checkpoints of each namespace stay. A
# namespace is counted on its own, so a subgraph's latest is never pruned to
# make room for the root's.
_PRUNE_SQL = (
    "DELETE FROM checkpoints c"
    " USING ("
    "   SELECT checkpoint_ns, checkpoint_id,"
    "          row_number() OVER (PARTITION BY checkpoint_ns ORDER BY checkpoint_id DESC) AS newest"
    "   FROM checkpoints"
    "   WHERE thread_id = %(thread_id)s"
    " ) ranked"
    " WHERE c.thread_id = %(thread_id)s"
    "   AND c.checkpoint_ns = ranked.checkpoint_ns"
    "   AND c.checkpoint_id = ranked.checkpoint_id"
    "   AND ranked.newest > %(keep_last)s"
)

_PRUNE_WRITES_SQL = (
    "DELETE FROM checkpoint_writes w"
    " WHERE w.thread_id = %(thread_id)s"
    "   AND NOT EXISTS ("
    "     SELECT 1 FROM checkpoints c"
    "     WHERE c.thread_id = w.thread_id"
    "       AND c.checkpoint_ns = w.checkpoint_ns"
    "       AND c.checkpoint_id = w.checkpoint_id"
    "   )"
)

# A channel value is stored once per version and shared by every checkpoint
# that points at it (`channel_versions`); one no checkpoint left points at is
# never read again. This is where the bytes are: measured each step saving
# the whole message list anew.
_PRUNE_BLOBS_SQL = (
    "DELETE FROM checkpoint_blobs b"
    " WHERE b.thread_id = %(thread_id)s"
    "   AND NOT EXISTS ("
    "     SELECT 1 FROM checkpoints c"
    "     WHERE c.thread_id = b.thread_id"
    "       AND c.checkpoint_ns = b.checkpoint_ns"
    "       AND (c.checkpoint -> 'channel_versions') ->> b.channel = b.version"
    "   )"
)


# Crew step mode: a member stepping in its own child workflow keeps its
# thread under the conversation's (`<conversation>/m/...`), so the erase finds
# it by that prefix. `left()` rather than `LIKE`: an id may hold `_` or `%`.
_SUB_THREADS_SQL = (
    "SELECT DISTINCT thread_id FROM checkpoints"
    " WHERE left(thread_id, length(%(prefix)s)) = %(prefix)s"
)


class TenantCheckpointer:
    """The ONLY path any Tamtree code takes to the thread store.
    Wraps AsyncPostgresSaver configured against the `threads` schema."""

    def __init__(self, saver: AsyncPostgresSaver) -> None:
        self._saver = saver

    @property
    def saver(self) -> AsyncPostgresSaver:
        """The underlying saver, for wiring into a compiled graph. Thread
        configs must still come from `config_for` — never hand-built."""
        return self._saver

    @staticmethod
    def thread_key(workspace_id: str, conversation_id: str) -> str:
        # Key is DERIVED from the tenant: a leaked/guessed conversation_id
        # can never address another workspace's thread.
        return f"{workspace_id}:{conversation_id}"

    def config_for(self, workspace_id: str, conversation_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": self.thread_key(workspace_id, conversation_id)}}

    async def setup(self) -> None:
        """Create the checkpointer tables (idempotent; boot-time on
        ai-workers, against the `threads` schema)."""
        await self._saver.setup()

    async def erase_conversation(self, workspace_id: str, conversation_id: str) -> None:
        """GDPR path: delete checkpoints/checkpoint_writes/checkpoint_blobs
        rows for the derived key; called per-thread by the privacy-erase
        sweep. The conversation's member threads (named under it) go too."""
        key = self.thread_key(workspace_id, conversation_id)
        await self._saver.adelete_thread(key)
        params = {"prefix": f"{key}/"}
        conn = self._saver.conn
        if isinstance(conn, AsyncConnectionPool):
            async with conn.connection() as pooled:
                rows = await (await pooled.execute(_SUB_THREADS_SQL, params)).fetchall()
        else:
            rows = await (await conn.execute(_SUB_THREADS_SQL, params)).fetchall()
        for row in rows:
            thread_id = row["thread_id"] if isinstance(row, dict) else row[0]
            await self._saver.adelete_thread(str(thread_id))

    async def prune(self, thread_key: str, keep_last: int = 20) -> None:
        """Checkpoint pruning: LangGraph needs only the latest
        checkpoint to resume; older ones are storage, not function. Their
        pending writes go with them, and so does every blob version no kept
        checkpoint points at (H-5b: the crew step calls this after
        each step, so a thread's store stays the size of its latest state)."""
        params = {"thread_id": thread_key, "keep_last": keep_last}
        conn = self._saver.conn
        if isinstance(conn, AsyncConnectionPool):
            async with conn.connection() as pooled:
                for sql in (_PRUNE_SQL, _PRUNE_WRITES_SQL, _PRUNE_BLOBS_SQL):
                    await pooled.execute(sql, params)
        else:
            for sql in (_PRUNE_SQL, _PRUNE_WRITES_SQL, _PRUNE_BLOBS_SQL):
                await conn.execute(sql, params)

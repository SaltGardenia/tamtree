"""The lifecycle stream, persisted.

Redis is the live transport and stays that way — but its stream
expires 24 h after the run's terminal event, and with it every think / act /
observe / guardrail the agent produced. `PersistentRunEventSink` composes with
`RedisRunEventStream` at the point the worker (and the API) wires its
`EventPublisher`: publish to Redis first — the live surface must not wait on
Postgres — then buffer the row and flush it to the month-partitioned
`run_events` table.

**Fail-soft, always.** Observability never fails a run: a Postgres hiccup logs
and drops the buffered rows, exactly the philosophy `telemetry.py` documents.
The live stream and the run itself are unaffected.

**Replay-safe.** Every `publish` call site is inside a Temporal activity
or an HTTP handler — never a workflow body — so nothing here touches workflow
history. Verified against `activities/pipeline/`, `activities/guardrails.py`
and `v1.py`; the engine's `workflows/` never publish.

**Token deltas are never persisted**: they are best-effort pub/sub
frames excluded from replay, and the assembled text is already in the step
output.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import ObjectStore
from tamtree_kernel.events import RunEvent, TokenEvent

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.telemetry import content_wanted, record_llm_call, record_tool_call
from tamtree_server.runs.events import TERMINAL_EVENTS, RedisRunEventStream

__all__ = [
    "CAPTURE_SETTING",
    "DEFAULT_RETENTION_DAYS",
    "MAX_RETENTION_DAYS",
    "MIN_RETENTION_DAYS",
    "PERSISTED_COLUMNS",
    "RETENTION_SETTING",
    "CaptureReader",
    "PersistentRunEventSink",
    "PgTraceStore",
]

logger = logging.getLogger("tamtree.runevents")

RETENTION_SETTING = "trace_retention_days"
CAPTURE_SETTING = "trace_capture_prompts"
DEFAULT_RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 365

# Promoted out of `payload` so the read API can filter without a jsonb scan.
PERSISTED_COLUMNS = ("member", "iteration", "step_id")

_INSERT = (
    "INSERT INTO run_events"
    " (workspace_id, run_id, seq, event, member, iteration, step_id, payload)"
    " VALUES (:workspace_id, :run_id, :seq, :event, :member, :iteration, :step_id,"
    " CAST(:payload AS jsonb))"
)

# (decision 3): a crew's steps are its step tree's
# work rows, every model call and every act (a delegation or a tool call), at
# any depth. Stored on the run as its terminal event is written: the trace is
# pruned by retention, and the list must not lose the count with it. The
# terminal event forces this flush, so the run's own buffered rows are in the
# same batch. A workflow run (a crew-as-node included) is left NULL: its steps
# are its `run_steps` rows.
_CREW_STEP_COUNT = (
    "UPDATE runs SET crew_step_count = (SELECT count(*) FROM run_events e"
    " WHERE e.run_id = :run_id AND e.event IN ('llm_call', 'act'))"
    " WHERE id = :run_id"
    " AND EXISTS (SELECT 1 FROM flows f WHERE f.id = runs.flow_id AND f.flow_type = 'crew')"
)


def _ts_ns(value: Any) -> int:
    """An event's ISO `ts` as epoch nanoseconds — the span clock for tool calls,
    which are timed by the events themselves rather than by when the sink got
    round to flushing them. Falls back to now for an unparseable stamp, so a bad
    timestamp costs a duration, not the span."""
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value).timestamp() * 1_000_000_000)
        except ValueError:
            pass
    return time.time_ns()


@dataclass(slots=True)
class _PendingAct:
    """An `act` waiting for the `observe` that ends its tool call.

    Held on the sink rather than resolved within one flush, because the two
    events routinely land in different batches — the buffer flushes every 32
    rows or 2 s, and a tool call takes as long as it takes. Pairing per flush
    would report almost every call as unobserved, which is the one thing that
    signal must not say when it isn't true.
    """

    run_id: str
    workspace_id: str
    seq: int
    iteration: int
    target: str
    act_type: str
    start_ns: int
    call_id: str | None = None
    member: str | None = None


def _row(event: RunEvent, workspace_id: str) -> dict[str, Any]:
    """One `run_events` row from a seq-stamped event."""
    return {
        "workspace_id": workspace_id,
        "run_id": event.run_id,
        "seq": event.seq,
        "event": event.event,
        "member": getattr(event, "member", None),
        "iteration": getattr(event, "iteration", None),
        "step_id": getattr(event, "step_id", None),
        "payload": event.model_dump_json(),
    }


class CaptureReader(Protocol):
    """The one thing the sink needs from the object store: read a body by key.

    Narrower than `ObjectStore` on purpose — the sink never writes, lists or
    deletes, and saying so keeps the export path's reach obvious.
    """

    async def get_bytes(self, key: str) -> bytes | None: ...


class PersistentRunEventSink:
    """`EventPublisher` that publishes live *and* persists.

    Buffered: rows flush when the buffer fills, when `flush_interval_s` has
    elapsed since the last flush, or immediately on an event the user is
    waiting to see survive — a terminal event or an `awaiting_human` pause,
    which can park a run for hours with rows still in memory. `close_run`
    flushes too, so nothing is stranded when a run ends.
    """

    def __init__(
        self,
        inner: RedisRunEventStream,
        engine: AsyncEngine,
        *,
        object_store: CaptureReader | None = None,
        batch_size: int = 32,
        flush_interval_s: float = 2.0,
    ) -> None:
        self._inner = inner
        self._engine = engine
        # Only read from when the operator turned prompt *export* on — the
        # captured bodies live here, not on the slim event.
        self._object_store = object_store
        self._batch_size = batch_size
        self._flush_interval_s = flush_interval_s
        self._buffer: list[dict[str, Any]] = []
        self._last_flush = time.monotonic()
        self._lock: asyncio.Lock | None = None
        # Acts awaiting their observe, per run. Mutated only under the
        # flush lock. Emptied at `close_run`, which is where a run's unpaired
        # acts become spans — so the map cannot grow past the tool calls
        # currently in flight on this worker.
        self._pending_acts: dict[str, list[_PendingAct]] = {}

    def _get_lock(self) -> asyncio.Lock:
        # Built lazily: the sink is constructed at boot, before the worker's
        # event loop exists.
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def publish(self, event: RunEvent, *, workspace_id: str) -> str:
        entry_id, stamped = await self._inner.publish_stamped(event, workspace_id=workspace_id)
        if stamped.event == "token":  # Deltas are never persisted
            return entry_id
        async with self._get_lock():
            self._buffer.append(_row(stamped, workspace_id))
            due = (
                len(self._buffer) >= self._batch_size
                or stamped.event in TERMINAL_EVENTS
                or stamped.event == "awaiting_human"
                or (time.monotonic() - self._last_flush) >= self._flush_interval_s
            )
            if due:
                await self._flush_locked()
        return entry_id

    async def publish_token(self, event: TokenEvent) -> None:
        await self._inner.publish_token(event)

    async def close_run(self, run_id: str) -> None:
        async with self._get_lock():
            await self._flush_locked()
            self._flush_pending_acts(run_id)
        await self._inner.close_run(run_id)

    async def flush(self) -> None:
        """Drain the buffer now (tests, shutdown)."""
        async with self._get_lock():
            await self._flush_locked()

    # -- reader side: pure delegation, so the sink is substitutable wherever
    # the API holds a `RunEventStream` (the SSE route).

    async def claim(self, run_id: str, workspace_id: str) -> None:
        await self._inner.claim(run_id, workspace_id)

    async def owner(self, run_id: str) -> str | None:
        return await self._inner.owner(run_id)

    def subscribe(
        self, run_id: str, last_event_id: str | None = None, *, block_ms: int = 1_000
    ) -> AsyncIterator[tuple[str, RunEvent]]:
        return self._inner.subscribe(run_id, last_event_id, block_ms=block_ms)

    def subscribe_with_tokens(
        self, run_id: str, last_event_id: str | None = None, *, block_ms: int = 1_000
    ) -> AsyncIterator[tuple[str, RunEvent]]:
        return self._inner.subscribe_with_tokens(run_id, last_event_id, block_ms=block_ms)

    async def _flush_locked(self) -> None:
        """Write and clear the buffer. Never raises: the rows are dropped and
        the failure logged, because a trace row must not fail a run."""
        if not self._buffer:
            return
        pending, self._buffer = self._buffer, []
        self._last_flush = time.monotonic()
        by_workspace: dict[str, list[dict[str, Any]]] = {}
        for row in pending:
            by_workspace.setdefault(row["workspace_id"], []).append(row)
        try:
            async with self._engine.begin() as conn:
                for workspace_id, rows in by_workspace.items():
                    # RLS: the policy column is checked on INSERT too, so the
                    # setting is set inside the writing transaction.
                    await set_tenant(conn, workspace_id)
                    await conn.execute(text(_INSERT), rows)
        except Exception:
            logger.warning(
                "run_events flush failed; dropped %d trace row(s)", len(pending), exc_info=True
            )
        else:
            await self._store_crew_step_counts(by_workspace)
        await self._emit_llm_spans(pending)
        self._emit_tool_spans(pending)

    async def _store_crew_step_counts(self, by_workspace: dict[str, list[dict[str, Any]]]) -> None:
        """Count a finished crew run's steps off the rows just written.

        Its own transaction, after the insert has committed: a failure here
        costs the count (the list falls back to the run's rows), never the
        trace rows. Never raises, for the same reason the flush doesn't."""
        ended = {
            workspace_id: [row["run_id"] for row in rows if row["event"] in TERMINAL_EVENTS]
            for workspace_id, rows in by_workspace.items()
        }
        if not any(ended.values()):
            return
        try:
            async with self._engine.begin() as conn:
                for workspace_id, run_ids in ended.items():
                    if not run_ids:
                        continue
                    await set_tenant(conn, workspace_id)
                    for run_id in run_ids:
                        await conn.execute(text(_CREW_STEP_COUNT), {"run_id": run_id})
        except Exception:
            logger.warning("crew step count not stored", exc_info=True)

    async def _emit_llm_spans(self, rows: list[dict[str, Any]]) -> None:
        """Each captured model call as a `gen_ai.chat` span under its step.

        Emitted here rather than from `PostgresRunStore` because `llm_call` data
        reaches the server on the event stream, not through the run store — and
        this flush is activity-side, so the replay-safety rule still holds.
        Runs after the DB write and independently of it: a Postgres hiccup must
        not also cost the operator their trace export.

        The prompt and completion are *not* on the event — puts the body
        in the object store and leaves a `payload_ref` — so exporting the words
        means reading them back. That read happens only when some destination
        may actually receive the text — the operator's `TAMTREE_OTEL_CONTENT`,
        or a workspace connector with `export_content`: with neither,
        the body is never even fetched. When it *is*
        on, the read runs inside the flush lock and so adds an object-store
        round trip per captured call to the publish path — the accepted price of
        a debugging posture nobody runs by default.
        """
        for row in rows:
            if row["event"] != "llm_call":
                continue
            try:
                payload = json.loads(row["payload"])
                messages, completion = await self._export_content(
                    payload, workspace_id=str(row["workspace_id"])
                )
                record_llm_call(
                    run_id=row["run_id"],
                    workspace_id=row["workspace_id"],
                    step_id=str(payload.get("step_id") or ""),
                    seq=int(row["seq"]),
                    model=str(payload.get("model") or ""),
                    provider=str(payload.get("provider") or ""),
                    tokens_in=int(payload.get("tokens_in") or 0),
                    tokens_out=int(payload.get("tokens_out") or 0),
                    cost_usd=float(payload.get("cost_usd") or 0.0),
                    duration_ms=int(payload.get("duration_ms") or 0),
                    messages=messages,
                    completion=completion,
                )
            except Exception:  # pragma: no cover - defensive: telemetry is never fatal
                logger.debug("llm_call span emission failed", exc_info=True)

    def _emit_tool_spans(self, rows: list[dict[str, Any]]) -> None:
        """Each tool call as an `execute_tool` span, from the act/observe
        pair that brackets it.

        An act and its observe carry the tool call's `call_id`, and
        the pairing is exact. Events from an older worker carry none, so the
        fallback is positional within an iteration: one AI message can request
        several tools at once, and the results come back in the order they
        were requested. Only acts without a `call_id` take part in the
        positional match — a crew member's steps share the lead's iteration
        and would otherwise close the lead's delegation.

        An `observe` with no pending act is dropped rather than guessed at: the
        `write_todos` tool reports as a `think` event but still produces a tool
        message, so orphan observes are normal, and the event carries no tool
        name to build a span from anyway.
        """
        for row in rows:
            if row["event"] not in ("act", "observe"):
                continue
            try:
                payload = json.loads(row["payload"])
                if row["event"] == "act":
                    self._pending_acts.setdefault(row["run_id"], []).append(
                        _PendingAct(
                            run_id=row["run_id"],
                            workspace_id=row["workspace_id"],
                            seq=int(row["seq"]),
                            iteration=int(payload.get("iteration") or 0),
                            target=str(payload.get("target") or ""),
                            act_type=str(payload.get("act_type") or "tool"),
                            start_ns=_ts_ns(payload.get("ts")),
                            call_id=payload.get("call_id"),
                            member=payload.get("member"),
                        )
                    )
                    continue
                act = self._take_pending_act(
                    row["run_id"], int(payload.get("iteration") or 0), payload.get("call_id")
                )
                if act is None:
                    continue
                record_tool_call(
                    run_id=act.run_id,
                    workspace_id=act.workspace_id,
                    step_id=str(row["step_id"] or ""),
                    seq=act.seq,
                    tool_name=act.target,
                    act_type=act.act_type,
                    member=act.member or payload.get("member"),
                    start_ns=act.start_ns,
                    end_ns=max(_ts_ns(payload.get("ts")), act.start_ns),
                    summary=payload.get("summary"),
                )
            except Exception:  # pragma: no cover - defensive: telemetry is never fatal
                logger.debug("tool span emission failed", exc_info=True)

    def _take_pending_act(
        self, run_id: str, iteration: int, call_id: str | None = None
    ) -> _PendingAct | None:
        """The act this observe ends, removed from the queue: the one with its
        `call_id`, or for an observe without one, the oldest unobserved act of
        this iteration that has none either."""
        pending = self._pending_acts.get(run_id)
        if not pending:
            return None
        for index, act in enumerate(pending):
            if call_id is not None:
                if act.call_id == call_id:
                    return pending.pop(index)
            elif act.call_id is None and act.iteration == iteration:
                return pending.pop(index)
        return None

    def _flush_pending_acts(self, run_id: str) -> None:
        """The run is over: whatever act never got an observe never will.

        Emitted as zero-duration spans marked unobserved rather than dropped —
        "the last thing this run did was call X and never come back" is the
        diagnosis, and a missing span looks like a tool that was never called.
        """
        for act in self._pending_acts.pop(run_id, []):
            try:
                record_tool_call(
                    run_id=act.run_id,
                    workspace_id=act.workspace_id,
                    step_id="",
                    seq=act.seq,
                    tool_name=act.target,
                    act_type=act.act_type,
                    start_ns=act.start_ns,
                    end_ns=act.start_ns,
                    observed=False,
                )
            except Exception:  # pragma: no cover - defensive
                logger.debug("dangling tool span emission failed", exc_info=True)

    async def _export_content(
        self, payload: dict[str, Any], *, workspace_id: str
    ) -> tuple[list[dict[str, Any]] | None, Any | None]:
        """The captured body, but only when it may leave the box.

        `content_wanted` is the widening of `otel_content_enabled`: the
        body is fetched when the operator's exporter may see it **or** when one
        of this workspace's own connectors asked for it. Who actually receives
        it is still decided per consumer, at export.

        Fail-soft in both directions: capture writes are best-effort, so the
        object may not exist, and a span carrying only tokens and timings is
        still worth exporting.
        """
        ref = payload.get("payload_ref")
        if not ref or self._object_store is None or not content_wanted(workspace_id):
            return None, None
        try:
            raw = await self._object_store.get_bytes(str(ref))
        except Exception:
            logger.debug("llm capture read-back failed; exporting timings only", exc_info=True)
            return None, None
        if raw is None:
            return None, None
        body = json.loads(raw)
        messages = body.get("messages")
        return (messages if isinstance(messages, list) else None), body.get("completion")


def clamp_retention_days(value: int) -> int:
    return max(MIN_RETENTION_DAYS, min(MAX_RETENTION_DAYS, value))


class PgTraceStore:
    """`TraceStore` seam (style): the retention sweep `TraceRetentionWorkflow`
    runs, on the worker's `tamtree_engine` login.

    Deletes are row-level, not partition drops: only the table's owner may
    detach or drop a partition, and the worker role is deliberately a
    non-owner. The partition workflow (`partitions.py`)
    owns the DDL in the other direction — creating months ahead — by borrowing
    exactly that one verb from the owner through a SECURITY DEFINER function;
    whole-partition reclamation would need the same treatment for DROP and
    still has no owner.
    """

    def __init__(self, engine: AsyncEngine, object_store: ObjectStore | None = None) -> None:
        self._engine = engine
        self._object_store = object_store

    async def capture_prompts_enabled(self, workspace_id: str) -> bool:
        """Opt-in per workspace, off by default. Read per segment
        so a toggle needs no restart; `workspaces` is the tenant root and
        carries no RLS, the same read the retention sweep makes."""
        async with self._engine.begin() as conn:
            enabled = (
                await conn.execute(
                    text(
                        "SELECT COALESCE((settings->>CAST(:key AS text))::boolean, false)"
                        " FROM workspaces WHERE id = :ws"
                    ),
                    {"key": CAPTURE_SETTING, "ws": workspace_id},
                )
            ).scalar_one_or_none()
        return bool(enabled)

    async def purge_expired_events(self, *, now: datetime, max_deletes_per_workspace: int) -> int:
        """Delete every `run_events` row past its workspace's retention window
        and reclaim the captured LLM payloads those rows referenced.
        Returns the number of rows deleted."""
        targets = await self._retention_targets()
        deleted = 0
        for workspace_id, retention_days in targets:
            cutoff = now - timedelta(days=retention_days)
            payload_refs: list[str] = []
            async with self._engine.begin() as conn:
                await set_tenant(conn, workspace_id)
                # The bodies live in the object store; collect their keys
                # before the referencing rows go away. A no-op until capture
                # writes its first `llm_call` row. Conversation debugging:
                # an `observe` row's whole tool result (`result_ref`) too.
                payload_refs = [
                    str(row.payload_ref)
                    for row in (
                        await conn.execute(
                            text(
                                "SELECT COALESCE(payload->>'payload_ref', payload->>'result_ref')"
                                " AS payload_ref FROM run_events"
                                " WHERE workspace_id = :ws AND created_at < :cutoff"
                                " AND event IN ('llm_call', 'observe')"
                                " AND COALESCE(payload->>'payload_ref', payload->>'result_ref')"
                                " IS NOT NULL"
                                " LIMIT :limit"
                            ),
                            {
                                "ws": workspace_id,
                                "cutoff": cutoff,
                                "limit": max_deletes_per_workspace,
                            },
                        )
                    ).all()
                ]
                # Keyed on the primary key, not `ctid`: on a partitioned table
                # `ctid` is only unique *within* a partition, so a ctid-based
                # delete could match a row in the wrong month.
                result = await conn.execute(
                    text(
                        "DELETE FROM run_events WHERE (id, created_at) IN ("
                        " SELECT id, created_at FROM run_events"
                        " WHERE workspace_id = :ws AND created_at < :cutoff"
                        " LIMIT :limit)"
                    ),
                    {"ws": workspace_id, "cutoff": cutoff, "limit": max_deletes_per_workspace},
                )
                deleted += result.rowcount or 0
            await self._delete_payloads(payload_refs)
        return deleted

    async def _retention_targets(self) -> list[tuple[str, int]]:
        """(workspace_id, retention_days) for every workspace. `workspaces` is
        the tenant root (no RLS — the policy column *is* its id), the same
        deliberately cross-workspace read `list_online_targets` makes."""
        async with self._engine.begin() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id,"
                        " COALESCE((settings->>CAST(:key AS text))::int,"
                        " CAST(:default_days AS int)) AS retention_days"
                        " FROM workspaces"
                    ),
                    {"key": RETENTION_SETTING, "default_days": DEFAULT_RETENTION_DAYS},
                )
            ).all()
        return [(str(row.id), clamp_retention_days(int(row.retention_days))) for row in rows]

    async def _delete_payloads(self, refs: Iterable[str]) -> None:
        """Reclaim captured prompt/response bodies. Row-before-object ordering
        means a failure here leaves an orphaned object, never a row pointing at
        absent bytes (GC reclaims it)."""
        if self._object_store is None:
            return
        for ref in refs:
            try:
                await self._object_store.delete(ref)
            except Exception:  # pragma: no cover - defensive: never fail the sweep
                logger.debug("trace payload delete failed for %s", ref, exc_info=True)

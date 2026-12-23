"""`runs`/`run_steps` persistence — the engine's `RunStore` protocol
backed by Postgres.

The worker is the single status writer; every transition takes the run's
row lock, enforces the state machine (`validate_transition`), and is
an idempotent no-op when the status is already in place (at-least-once
activity retries). Step writes upsert on (run_id, node_id). All statements
run inside a transaction carrying `app.workspace_id`, so RLS applies —
the worker connects as the non-owner `tamtree_engine` role.
"""

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import (
    PER_ITEM_RUN_CAP,
    PolledRunSpec,
    PolledTrigger,
    RunLifecycleStatus,
    StepRecord,
    TriggeredRun,
    UsageTotals,
    validate_transition,
)
from tamtree_engine.lifecycle import TERMINAL_STATUSES
from tamtree_engine.models import ClaimedReply, HumanMessage, RunOrigin
from tamtree_kernel.ids import uuid7
from temporalio.client import Client

from tamtree_server.agents.conversation_queue import advance_conversation, start_crew_turn
from tamtree_server.db.tenant import set_tenant
from tamtree_server.models.budget_gate import budget_block
from tamtree_server.platform import telemetry
from tamtree_server.platform.telemetry import record_soft_failure
from tamtree_server.runs.concurrency import concurrency_exceeded
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run

__all__ = ["PostgresPluginGate", "PostgresRunStore", "write_trigger_state"]

logger = logging.getLogger(__name__)

# Mirrors webhook.py's RESPOND_NODE_TYPE (kept local — importing from webhook
# would cycle, since webhook.py imports from this module).
_RESPOND_NODE_TYPE = "tamtree.respond_to_webhook"

# Engine-fired triggers (schedules, error handlers) are run triggers
# too — same `run.trigger` action the API surfaces use, written under the
# worker role's 0024 INSERT grant.
_AUDIT_INSERT = text(
    "INSERT INTO audit_log (workspace_id, actor_role, action, target_type,"
    " target_id, outcome, metadata)"
    " VALUES (:ws, 'system', :action, 'flow', :flow, :outcome, CAST(:metadata AS jsonb))"
)


# Sample cap. `last_sample` is a convenience — it shows the user what
# arrived and gives the pills real field names — never the payload of
# record (that is the run's own trigger input, in the object store). 16 KB keeps
# a health read cheap no matter how fat a tenant's events are.
SAMPLE_MAX_BYTES = 16 * 1024


def _source_rank(expr: str) -> str:
    """How little a pricing rung is worth, as SQL. `unpriced` < `catalog` <
    everything exact — the same ordering `tamtree_kernel.pricing.weakest_source`
    applies within one attempt, expressed here so it can be applied across
    them without reading the row into Python first."""
    return f"CASE {expr} WHEN 'unpriced' THEN 0 WHEN 'catalog' THEN 1 ELSE 2 END"


#: Decision 5: the usage columns of a step that just spent, folded into what the
#: step had already spent on earlier attempts.
#:
#: This fragment is used **only** when the ledger insert above actually wrote a
#: row, which is what makes adding safe: the `NOT EXISTS` guard has already
#: decided whether this is new spend or a redelivery of an attempt that is on
#: record, so a redelivered write adds nothing and a genuine retry adds its own.
#: Every other write — the opening `running` row of any attempt, every non-AI
#: step — leaves these four columns out of the SET clause entirely, which is
#: what stops a retry's opening write from zeroing what the first attempt spent.
#:
#: Deriving the columns from the ledger with a subquery would have been the
#: obvious alternative and is the wrong one: `usage_ledger` is partitioned by
#: `created_at`, a `(run_id, node_id)` lookup carries no partition key, and so
#: every step write in the product would probe every monthly partition.
#:
#: `cost_usd` adds only what it knows. An attempt nothing could price carries
#: NULL and must leave the running total alone rather than erase it — while the
#: *label* still drops to `unpriced`, because a total missing one attempt's cost
#: is not an exact figure no matter how exact the attempts in it were.
_USAGE_ACCUMULATE = (
    " tokens_in = run_steps.tokens_in + :tokens_in,"
    " tokens_out = run_steps.tokens_out + :tokens_out,"
    " cost_usd = CASE WHEN CAST(:cost_usd AS numeric) IS NULL THEN run_steps.cost_usd"
    " ELSE COALESCE(run_steps.cost_usd, 0) + CAST(:cost_usd AS numeric) END,"
    " cost_source = CASE"
    " WHEN CAST(:cost_source AS text) IS NULL THEN run_steps.cost_source"
    " WHEN run_steps.cost_source IS NULL THEN CAST(:cost_source AS text)"
    f" WHEN {_source_rank('CAST(:cost_source AS text)')}"
    f" < {_source_rank('run_steps.cost_source')} THEN CAST(:cost_source AS text)"
    " ELSE run_steps.cost_source END,"
)


def _capped_sample(sample: dict[str, Any]) -> dict[str, Any]:
    """`sample` when it serializes under the cap, else a marker in its place.

    Slicing the encoded JSON at 16 KB would store a broken object, and the
    pills that read this need whole keys — so an oversized sample is reported
    as oversized rather than half-stored.
    """
    encoded = json.dumps(sample, default=str).encode("utf-8")
    if len(encoded) <= SAMPLE_MAX_BYTES:
        return sample
    return {"truncated": True, "bytes": len(encoded)}


# Crew topology: a crew has no triggers. `validate_flow`
# refuses to publish a crew holding a trigger node, so no live registration
# should point a fire path at a crew — but if a trigger/webhook row was injected
# out of band, the fire is refused (never started as a PipelineWorkflow) and
# recorded with this author-facing reason on the health row (`last_status`
# 'refused'; the editor maps it to plain language).
CREW_TRIGGER_REFUSED = (
    "this flow is an AI crew — crews run through conversations, not triggers, so nothing ran"
)


async def write_trigger_state(
    conn: AsyncConnection,
    trigger_id: str,
    *,
    status: str,
    cursor: dict[str, Any] | None = None,
    seen_keys: list[str] | None = None,
    sample: dict[str, Any] | None = None,
    error: str | None = None,
    fired_delta: int = 0,
    filtered_delta: int = 0,
) -> None:
    """UPDATE `trigger_state` in the caller's (already
    workspace-scoped) transaction — always the health fields, and
    cursor/seen_keys/sample/counters only when supplied.

    Module-level rather than a `PostgresRunStore` method because the fire paths
    do not share a process: the poll fire writes it from the worker (engine
    role, atomically with the run row — the exactly-once seam), while the
    webhook ingress writes it from the API (app role, best-effort). One
    statement builder keeps the two from drifting apart.
    """
    sets = [
        "last_status = :status",
        "last_error = :error",
        "last_fire_at = now()",
        "updated_at = now()",
    ]
    params: dict[str, Any] = {"tid": trigger_id, "status": status, "error": error}
    if cursor is not None:
        sets.append("cursor = CAST(:cursor AS jsonb)")
        params["cursor"] = json.dumps(cursor)
    if seen_keys is not None:
        sets.append("seen_keys = :seen_keys")
        params["seen_keys"] = seen_keys
    if sample is not None:
        sets.append("last_sample = CAST(:sample AS jsonb)")
        params["sample"] = json.dumps(_capped_sample(sample), default=str)
    if fired_delta:
        sets.append("fired_count = fired_count + :fired_delta")
        params["fired_delta"] = fired_delta
    if filtered_delta:
        sets.append("filtered_count = filtered_count + :filtered_delta")
        params["filtered_delta"] = filtered_delta
    await conn.execute(
        text(f"UPDATE trigger_state SET {', '.join(sets)} WHERE trigger_id = :tid"),
        params,
    )


#: `runs.stopped_by` for a cancel the engine made itself, keyed by the
#: `cancel_reason` finalize writes into `runs.error.message`
#: (`FinalizeRunInput`): the budget kill-switch or cost cap, and a chat turn a
#: newer message superseded.
_ENGINE_STOPS = {"budget_exceeded": "budget", "superseded": "system"}


class PostgresRunStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def _begin(self, conn: AsyncConnection, workspace_id: str) -> None:
        await set_tenant(conn, workspace_id)

    async def _audit_fire_skip(
        self, workspace_id: str, flow_id: str, *, trigger: str, action: str
    ) -> None:
        """A fire silently skipped by a workspace gate — the
        budget kill-switch (`budget.kill_switch`) or the concurrent-run
        quota (`run.concurrency_skip`) — leaves a denied row (the HTTP
        surfaces get a caller-visible 402/429 instead; skipped fires have no
        caller). Its own best-effort transaction — the skip itself must
        never fail."""
        try:
            async with self._engine.begin() as conn:
                await self._begin(conn, workspace_id)
                await conn.execute(
                    _AUDIT_INSERT,
                    {
                        "ws": workspace_id,
                        "action": action,
                        "flow": flow_id,
                        "outcome": "denied",
                        "metadata": json.dumps({"trigger": trigger, "reason": "fire_skipped"}),
                    },
                )
        except Exception:
            logger.warning("%s audit write failed", action, exc_info=True)
            record_soft_failure("audit.run_store")

    async def transition_run(
        self,
        workspace_id: str,
        run_id: str,
        status: RunLifecycleStatus,
        *,
        error: dict[str, str] | None = None,
        output_ref: str | None = None,
    ) -> str | None:
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text("SELECT status FROM runs WHERE id = :run_id FOR UPDATE"),
                    {"run_id": run_id},
                )
            ).first()
            if row is None:
                raise LookupError(f"run {run_id!r} not found in workspace {workspace_id!r}")
            if not validate_transition(row.status, status):
                return None  # idempotent retry
            params: dict[str, Any] = {"run_id": run_id, "status": status}
            sets = "status = :status, updated_at = now()"
            if status == "running":
                sets += ", started_at = COALESCE(started_at, now())"
            if status in TERMINAL_STATUSES:
                # Record_usage: roll the per-step usage up onto the
                # run row in the same terminal transition.
                sets += (
                    ", completed_at = now()"
                    ", tokens_in = (SELECT COALESCE(SUM(tokens_in), 0)"
                    "   FROM run_steps WHERE run_id = :run_id)"
                    ", tokens_out = (SELECT COALESCE(SUM(tokens_out), 0)"
                    "   FROM run_steps WHERE run_id = :run_id)"
                    ", total_cost_usd = (SELECT COALESCE(SUM(cost_usd), 0)"
                    "   FROM run_steps WHERE run_id = :run_id)"
                )
            if status == "succeeded":
                # Run-level output assembly (deferred, never built —
                # `runs.output_ref` stayed NULL on every completed run). Same
                # precedence webhook.py's `_wait_terminal` caller already reads
                # by hand: an explicit `respond_to_webhook` step (earliest by),
                # else the last step that wrote a doc.
                # An explicit `output_ref` comes first: a crew turn's answer is
                # the run's output and no step's.
                params["respond_node_type"] = _RESPOND_NODE_TYPE
                params["explicit_output_ref"] = output_ref
                sets += (
                    ", output_ref = COALESCE(CAST(:explicit_output_ref AS text),"
                    "   (SELECT output_ref FROM run_steps WHERE run_id = :run_id"
                    "    AND node_type = :respond_node_type AND output_ref IS NOT NULL"
                    "    ORDER BY step_index ASC LIMIT 1),"
                    "   (SELECT output_ref FROM run_steps WHERE run_id = :run_id"
                    "    AND output_ref IS NOT NULL ORDER BY step_index DESC LIMIT 1))"
                )
            if error is not None:
                sets += ", error = CAST(:error AS jsonb)"
                params["error"] = _as_json(error)
            engine_stop = _ENGINE_STOPS.get((error or {}).get("message", ""))
            if status == "cancelled" and engine_stop is not None:
                # The engine's own stops. A person's or API key's was written
                # by the cancel route before it cancelled, and is kept.
                sets += ", stopped_by = COALESCE(stopped_by, :stopped_by)"
                params["stopped_by"] = engine_stop
            updated = await conn.execute(
                text(
                    f"UPDATE runs SET {sets} WHERE id = :run_id"
                    " RETURNING flow_id, flow_version, conversation_id,"
                    " started_at, completed_at,"
                    " tokens_in, tokens_out, total_cost_usd, error, trust_status, output_ref,"
                    # The end user hangs off the conversation, not the
                    # run. A correlated subselect in the RETURNING list keeps it
                    # to one statement — a primary-key lookup on a row this
                    # transaction is already entitled to see (RLS is satisfied
                    # by the `app.workspace_id` set above, and every role holds
                    # SELECT on `conversations` from 0002).
                    " (SELECT c.end_user_id FROM conversations c"
                    "  WHERE c.id = runs.conversation_id) AS end_user_id"
                ),
                params,
            )
            terminal_row = updated.first() if status in TERMINAL_STATUSES else None
        # Observability: emit once, after the terminal transition commits,
        # from this activity/handler context (never a workflow body → replay-safe).
        if terminal_row is not None:
            duration_seconds: float | None = None
            if terminal_row.started_at is not None and terminal_row.completed_at is not None:
                duration_seconds = (
                    terminal_row.completed_at - terminal_row.started_at
                ).total_seconds()
            telemetry.record_run_finished(
                run_id=run_id,
                workspace_id=workspace_id,
                flow_id=str(terminal_row.flow_id) if terminal_row.flow_id else None,
                status=status,
                duration_seconds=duration_seconds,
                tokens_in=int(terminal_row.tokens_in or 0),
                tokens_out=int(terminal_row.tokens_out or 0),
                cost_usd=float(terminal_row.total_cost_usd or 0),
                # Read back off the committed row rather than trusting
                # this call's argument — a run can be failed by a transition
                # that carries no text while the row already holds the cause.
                error=terminal_row.error if isinstance(terminal_row.error, dict) else None,
                # The attributes external platforms segment on, all off
                # the same RETURNING — never a second query on the terminal path.
                flow_version=int(terminal_row.flow_version)
                if terminal_row.flow_version is not None
                else None,
                conversation_id=str(terminal_row.conversation_id)
                if terminal_row.conversation_id
                else None,
                end_user_id=str(terminal_row.end_user_id) if terminal_row.end_user_id else None,
                # The rollup as it stands at the terminal transition.
                # Best-effort by design: an async-tier verdict that
                # lands after this point raises the row but not the span — the
                # span is already exported, and the run's own decision log
                # stays the record for late escalations.
                trust_status=str(terminal_row.trust_status) if terminal_row.trust_status else None,
            )
        if terminal_row is not None and terminal_row.output_ref:
            return str(terminal_row.output_ref)
        return None

    async def record_step(self, record: StepRecord) -> None:
        async with self._engine.begin() as conn:
            await self._begin(conn, record.workspace_id)
            params: dict[str, Any] = {
                "run_id": record.run_id,
                "workspace_id": record.workspace_id,
                "node_id": record.node_id,
                "node_type": record.node_type,
                "step_index": record.step_index,
                # Decision 5: which try this is. Only the ledger insert reads it
                # — `run_steps` stays one row per step, and gets its usage as the
                # sum over the attempts below.
                "attempt": record.attempt,
                "status": record.status,
                "output_ref": record.output_ref,
                "duration_ms": record.duration_ms,
                "error": _as_json(record.error) if record.error is not None else None,
                "tokens_in": record.tokens_in,
                "tokens_out": record.tokens_out,
                "cost_usd": record.cost_usd,
                # Which rung of the pricing ladder produced that number.
                # COALESCEd on update for the same reason the counts are — the
                # opening `running` write knows no cost and must not erase one.
                "cost_source": record.cost_source,
                # The model this step ran on. `run_steps.model` has existed
                # since 0002 and was never written: `StepRecord` carried it all
                # the way here and the statements below simply left the column
                # out, so every step row said NULL while its ledger row named
                # the model. Bound under its own name because the ledger insert
                # injects a `:model` of its own, which must stay the raw value
                # the record carries; this one is NULLed when empty so the
                # COALESCE below can tell "no model" from "not learnt yet".
                "step_model": record.model or None,
                # Unset on the opening `running` write and on every
                # caller that cannot measure them — see the COALESCE below.
                "items_in": record.items_in,
                "items_out": record.items_out,
                "ports": _as_json(record.ports) if record.ports is not None else None,
                "iteration": record.iteration,
                # Same rule as the counts above — unset on the opening
                # `running` write, and on every caller that has no state to
                # report.
                "variables": (_as_json(record.variables) if record.variables is not None else None),
                # (F): the step's captured stdout. Same rule again — unset
                # on the opening `running` write and on every node that runs no
                # authored code, so the COALESCE below leaves the column alone
                # rather than recording a false "it printed nothing".
                "logs": (_as_json(record.logs) if record.logs is not None else None),
                # The redacted Sent record. Same rule as
                # `logs`: unset on the opening write and for a step that
                # reports nothing, so the COALESCE leaves the column alone.
                "sent": (_as_json(record.sent) if record.sent is not None else None),
                # 2.8.0: what the step found. Same rule as `logs`.
                "findings": (_as_json(record.findings) if record.findings is not None else None),
                # The first item's fields. Same rule as
                # `logs`: unset on the opening write, so the COALESCE keeps it.
                "output_preview": (
                    _as_json(record.output_preview) if record.output_preview is not None else None
                ),
                # Insert-only, like `node_type`: the write that creates the row
                # knows whether the step executed or replayed pinned data.
                "origin": record.origin,
                # Insert-only too.
                "source": record.source,
                "source_run_id": record.source_run_id,
                "stale": record.stale,
            }
            #: Empty unless the ledger insert below writes a row — see
            #: `_USAGE_ACCUMULATE`. The two must agree: adding to `run_steps`
            #: without a ledger row (or the reverse) is how the two numbers
            #: drifted apart in the first place.
            usage = ""
            # Keyed on `cost_source`, which is set exactly when the node
            # reported a call: an `unpriced` call with no tokens carries
            # neither a count nor a cost, and gating on those alone left it off
            # the ledger — invisible to `unpriced_block_count` as well.
            if (
                record.tokens_in
                or record.tokens_out
                or record.cost_usd
                or record.cost_source is not None
            ):
                # Append-only ledger row, in the same transaction as the
                # step write and exactly once per (run_id, node_id, attempt) —
                # the NOT EXISTS guard absorbs at-least-once redelivery of *this*
                # attempt, and decision 5 added `attempt` so that a genuine
                # second run of the node is no longer mistaken for one. Before
                # it, a step that failed twice and succeeded on the third try
                # ledgered only the first attempt's spend.
                #
                # Written **before** the step upsert, not after: the upsert now
                # reads its usage columns back out of the ledger, so the row has
                # to be there first.
                ledgered = await conn.execute(
                    text(
                        "INSERT INTO usage_ledger (workspace_id, run_id, node_id,"
                        " attempt, provider, model, tokens_in, tokens_out,"
                        " cost_usd, cost_source)"
                        " SELECT :workspace_id, :run_id, :node_id, :attempt,"
                        " :provider, :model, :tokens_in, :tokens_out, :cost_usd,"
                        " :cost_source"
                        " WHERE NOT EXISTS (SELECT 1 FROM usage_ledger"
                        # `IS NOT DISTINCT FROM`, not `=`. Ingest spend
                        # carries a NULL run_id (0075), and `NULL = NULL` is
                        # NULL — so `=` would make this guard always pass and
                        # silently stop deduplicating for exactly those rows.
                        " WHERE run_id IS NOT DISTINCT FROM :run_id"
                        " AND node_id = :node_id AND attempt = :attempt)"
                    ),
                    params | {"provider": record.provider, "model": record.model},
                )
                # `rowcount == 0` means the guard matched: this exact attempt is
                # already on the ledger (Temporal redelivered the activity after
                # it committed), so its spend must not be counted a second time.
                usage = _USAGE_ACCUMULATE if ledgered.rowcount else ""
            updated = await conn.execute(
                text(
                    "UPDATE run_steps SET status = :status, output_ref = :output_ref,"
                    " duration_ms = :duration_ms, error = CAST(:error AS jsonb),"
                    # Decision 5: a step's usage is the sum over its *attempts*,
                    # so a write that spent adds to the row and every other write
                    # leaves these columns alone (`usage` is empty). Assignment
                    # made `run_steps` keep whichever attempt wrote last, and let
                    # a retry's opening `running` write — which knows no usage at
                    # all — zero what the previous attempt had spent.
                    f"{usage}"
                    # COALESCE, not assignment. A step is upserted twice —
                    # `running` on the way in, terminal on the way out — and the
                    # counts are only knowable at one of those two moments
                    # (which one depends on the field). Assigning would let
                    # whichever write happens to be second erase what the first
                    # measured; this way an unset value means "I did not learn
                    # anything new", never "set it back to nothing". Clearing a
                    # count is not a thing any caller needs to do.
                    " model = COALESCE(:step_model, model),"
                    " items_in = COALESCE(:items_in, items_in),"
                    " items_out = COALESCE(:items_out, items_out),"
                    " ports = COALESCE(CAST(:ports AS jsonb), ports),"
                    " variables = COALESCE(CAST(:variables AS jsonb), variables),"
                    " logs = COALESCE(CAST(:logs AS jsonb), logs),"
                    " sent = COALESCE(CAST(:sent AS jsonb), sent),"
                    " findings = COALESCE(CAST(:findings AS jsonb), findings),"
                    " output_preview = COALESCE(CAST(:output_preview AS jsonb), output_preview),"
                    " iteration = COALESCE(:iteration, iteration), updated_at = now()"
                    " WHERE run_id = :run_id AND node_id = :node_id"
                ),
                params,
            )
            if updated.rowcount == 0:
                await conn.execute(
                    text(
                        "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id,"
                        " node_type, status, output_ref, duration_ms, error,"
                        " tokens_in, tokens_out, cost_usd, cost_source, model,"
                        " items_in, items_out, ports, variables, logs, sent, findings,"
                        " output_preview, iteration, origin, source, source_run_id, stale)"
                        " VALUES (:run_id, :workspace_id, :step_index, :node_id,"
                        " :node_type, :status, :output_ref, :duration_ms,"
                        " CAST(:error AS jsonb), :tokens_in, :tokens_out, :cost_usd,"
                        " :cost_source, :step_model,"
                        " :items_in, :items_out, CAST(:ports AS jsonb),"
                        " CAST(:variables AS jsonb), CAST(:logs AS jsonb), CAST(:sent AS jsonb),"
                        " CAST(:findings AS jsonb), CAST(:output_preview AS jsonb),"
                        " :iteration, :origin,"
                        " :source, CAST(:source_run_id AS uuid), :stale)"
                    ),
                    params,
                )
        # Observability: count the terminal step + emit its gen_ai span
        # (per-step token/cost as attributes) after the write commits.
        telemetry.record_step_finished(record)

    async def budget_exceeded(self, workspace_id: str) -> bool:
        """Kill-switch check: the workspace's enabled budget, evaluated at
        the step boundary. One round trip; the ledger scan only runs when an
        enabled budget row exists.

        The policy itself lives in `budget_gate` — the engine-side kill switch
        and the HTTP admission gates were two hand-copied SQL strings until
        decision 1 gave the budget a second reason to refuse, and a run blocked
        on one path and admitted on the other is worse than either answer."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            return await budget_block(conn, workspace_id) is not None

    async def spent_usd(self, workspace_id: str, run_id: str, *, step_prefix: str = "") -> float:
        """The summed cost of this run's steps under `step_prefix` — a
        crew's lead, members and pipeline-as-tool children all write theirs
        under the crew's prefix. `starts_with`, not `LIKE`, because a node id
        may contain `_`."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            total = (
                await conn.execute(
                    text(
                        "SELECT COALESCE(SUM(cost_usd), 0) FROM run_steps"
                        " WHERE run_id = :run_id AND starts_with(node_id, :prefix)"
                    ),
                    {"run_id": run_id, "prefix": step_prefix},
                )
            ).scalar_one()
        return float(total)

    async def reserve_cost(
        self,
        workspace_id: str,
        run_id: str,
        key: str,
        amount_usd: float,
        *,
        cap_usd: float,
        step_prefix: str = "",
    ) -> bool:
        """One transaction. The run row's lock serializes every
        reservation of the run, so two parallel members can never both see
        the same room. Spent (as `spent_usd`) plus the run's other live
        reservations plus this one must fit under the cap."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            locked = (
                await conn.execute(
                    text("SELECT 1 FROM runs WHERE id = :run_id AND workspace_id = :ws FOR UPDATE"),
                    {"run_id": run_id, "ws": workspace_id},
                )
            ).scalar_one_or_none()
            if locked is None:
                return False
            committed = (
                await conn.execute(
                    text(
                        "SELECT"
                        " (SELECT COALESCE(SUM(cost_usd), 0) FROM run_steps"
                        "   WHERE run_id = :run_id AND starts_with(node_id, :prefix))"
                        " + (SELECT COALESCE(SUM(amount_usd), 0) FROM run_cost_reservations"
                        "   WHERE run_id = :run_id AND workspace_id = :ws"
                        "   AND starts_with(reservation_key, :prefix)"
                        "   AND reservation_key <> :key)"
                    ),
                    {"run_id": run_id, "ws": workspace_id, "prefix": step_prefix, "key": key},
                )
            ).scalar_one()
            if float(committed) + amount_usd > cap_usd:
                return False
            await conn.execute(
                text(
                    "INSERT INTO run_cost_reservations"
                    " (workspace_id, run_id, reservation_key, amount_usd)"
                    " VALUES (:ws, :run_id, :key, :amount)"
                    " ON CONFLICT (run_id, reservation_key)"
                    " DO UPDATE SET amount_usd = EXCLUDED.amount_usd, created_at = now()"
                ),
                {"ws": workspace_id, "run_id": run_id, "key": key, "amount": amount_usd},
            )
        return True

    async def release_cost(self, workspace_id: str, run_id: str, key: str | None = None) -> None:
        """Drop one settled reservation, or all of a run's."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            await conn.execute(
                text(
                    "DELETE FROM run_cost_reservations"
                    " WHERE run_id = :run_id AND workspace_id = :ws"
                    " AND (CAST(:key AS text) IS NULL OR reservation_key = :key)"
                ),
                {"run_id": run_id, "ws": workspace_id, "key": key},
            )

    async def agents_may_run_code(self, workspace_id: str) -> bool:
        """The workspace's "Agents may run code" switch."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            allowed = (
                await conn.execute(
                    text("SELECT agents_may_run_code FROM workspaces WHERE id = :ws"),
                    {"ws": workspace_id},
                )
            ).scalar_one_or_none()
        return bool(allowed)

    async def run_origin(self, workspace_id: str, run_id: str) -> RunOrigin | None:
        """What started the run, for a crew step deciding whether its
        trigger data is someone else's text."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT trigger_type, end_user_id FROM runs"
                        " WHERE id = :id AND workspace_id = :ws"
                    ),
                    {"id": run_id, "ws": workspace_id},
                )
            ).one_or_none()
        if row is None:
            return None
        return RunOrigin(
            trigger_type=row.trigger_type,
            end_user_id=None if row.end_user_id is None else str(row.end_user_id),
        )

    async def largest_output_tokens(
        self, workspace_id: str, run_id: str, *, member: str | None
    ) -> int:
        """Crew economy: the largest `tokens_out` of one step's usage row
        for this agent. The lead's rows are `crew-usage:<step>`; a member's are
        `crew-usage:m:<turn>:<call>:<step>:<member>`, whatever
        delegation. Summary rows (`…:<agent>-summary`) match neither."""
        if member is None:
            where = "node_id ~ '^crew-usage:[0-9]+$'"
            params: dict[str, Any] = {"run_id": run_id}
        else:
            where = "node_id LIKE 'crew-usage:m:%' AND right(node_id, length(:suffix)) = :suffix"
            params = {"run_id": run_id, "suffix": f":{member}"}
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            largest = (
                await conn.execute(
                    text(
                        "SELECT COALESCE(MAX(tokens_out), 0) FROM run_steps"
                        f" WHERE run_id = :run_id AND node_type = 'crew.usage' AND {where}"
                    ),
                    params,
                )
            ).scalar_one()
        return int(largest)

    async def usage_totals(self, workspace_id: str, run_id: str) -> UsageTotals:
        """Record_usage read-back: the run's summed step usage."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT COALESCE(SUM(tokens_in), 0) AS tokens_in,"
                        " COALESCE(SUM(tokens_out), 0) AS tokens_out,"
                        # SUM skips NULLs, so an unpriced step contributes
                        # nothing here and the run reads low. That is deliberate
                        # and is why `cost_source` exists — reports the band
                        # (`cost_exact` + `cost_estimated` + `unpriced_calls`)
                        # rather than letting one number imply it is the truth.
                        " COALESCE(SUM(cost_usd), 0) AS total_cost_usd"
                        " FROM run_steps WHERE run_id = :run_id"
                    ),
                    {"run_id": run_id},
                )
            ).first()
        if row is None:
            return UsageTotals()
        return UsageTotals(
            tokens_in=int(row.tokens_in),
            tokens_out=int(row.tokens_out),
            total_cost_usd=row.total_cost_usd,
        )

    async def clear_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str
    ) -> None:
        """`finalize_conversation`: compare-and-swap NULL — only the
        workflow the pointer still names may clear it, so a successor
        started by a racing message keeps its pointer. Idempotent (a retry
        matches zero rows)."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            await conn.execute(
                text(
                    "UPDATE conversations SET current_workflow_id = NULL, updated_at = now()"
                    " WHERE id = :id AND current_workflow_id = :workflow_id"
                ),
                {"id": conversation_id, "workflow_id": workflow_id},
            )

    async def advance_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str, temporal: Client
    ) -> str | None:
        """Chat midturn message: `conversation_queue.advance_conversation`
        in its own workspace-scoped transaction, for the worker's activity."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            turn = await advance_conversation(
                conn, conversation_id, expected_workflow_id=workflow_id
            )
        if turn is None:
            return None
        # After commit, so the conversation's lock isn't held across Temporal.
        await start_crew_turn(temporal, turn)
        return turn.run_id

    async def claim_queued_reply(
        self, workspace_id: str, conversation_id: str, *, run_id: str
    ) -> ClaimedReply | None:
        """Chat midturn message: the oldest message waiting behind this
        turn becomes the reply to the question it parked on. Delivered here
        rather than started as its own turn; `deliver_message` cancels the
        queued run that was holding its place."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT id, payload FROM conversation_messages"
                        " WHERE conversation_id = :c AND status = 'pending'"
                        " AND disposition = 'queued' ORDER BY seq LIMIT 1"
                    ),
                    {"c": conversation_id},
                )
            ).first()
        if row is None:
            return None
        if not await self.deliver_message(
            workspace_id, conversation_id, str(row.id), run_id=run_id
        ):
            return None  # cancelled or expired a moment ago
        return ClaimedReply(
            message_id=str(row.id), message=HumanMessage.model_validate(row.payload)
        )

    async def take_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> HumanMessage | None:
        """(design): the message a turn was started for, when the
        Update that should have carried it never landed. Postgres is the
        source of truth; the delivered mark is `deliver_message`'s."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            payload = (
                await conn.execute(
                    text("SELECT payload FROM conversation_messages WHERE id = :id"),
                    {"id": message_id},
                )
            ).scalar_one_or_none()
        if payload is None or not await self.deliver_message(
            workspace_id, conversation_id, message_id, run_id=run_id
        ):
            return None
        return HumanMessage.model_validate(payload)

    async def deliver_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> bool:
        """Chat midturn message: the consumer's compare-and-swap from
        `pending` (design) — the only place a message becomes `delivered`.

        A message routing queued on another run after an Update that timed out
        but was in fact accepted is answered here instead; that queued run has
        nothing left to answer, so it is cancelled (design)."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            # Routing holds this lock from inserting the message until it
            # commits, across the Update it offers the message with — and the
            # crew may accept that before the commit. Waiting here is what
            # makes the row visible rather than "gone".
            await conn.execute(
                text("SELECT 1 FROM conversations WHERE id = :c FOR UPDATE"),
                {"c": conversation_id},
            )
            row = (
                await conn.execute(
                    text(
                        "SELECT status, run_id FROM conversation_messages WHERE id = :id FOR UPDATE"
                    ),
                    {"id": message_id},
                )
            ).first()
            if row is None:
                return False  # erased with its conversation
            if row.status != "pending":
                return row.status == "delivered" and str(row.run_id) == run_id
            await conn.execute(
                text(
                    "UPDATE conversation_messages SET status = 'delivered',"
                    " delivered_at = now(), run_id = :run_id"
                    " WHERE id = :id AND workspace_id = :ws"
                ),
                {"id": message_id, "run_id": run_id, "ws": workspace_id},
            )
        superseded = str(row.run_id) if row.run_id is not None else None
        if superseded is not None and superseded != run_id:
            await self.transition_run(workspace_id, superseded, "cancelled")
        return True

    async def create_triggered_run(
        self,
        workspace_id: str,
        flow_id: str,
        trigger_type: str,
        *,
        idempotency_key: str,
        trigger_id: str | None = None,
    ) -> TriggeredRun | None:
        """ "created by the schedule": one queued run pinned to
        the published version — None when the flow is inactive/unpublished
        (a Schedule can fire mid-deactivation; skip, don't fail), when the
        budget kill-switch is on, or when the concurrent-run quota is
        reached. The idempotency key (unique per fire) makes activity
        retries replay the original run instead of starting a second one.

        `trigger_id` makes the fire report its health, including
        the skips: budget and quota skips are silent by design — no caller, no
        HTTP status — so `last_status='skipped'` is the only place a tenant can
        see that their schedule is being gated. None (an earlier Schedule)
        records nothing."""
        if await self.budget_exceeded(workspace_id):
            # Schedule/webhook fires have no HTTP surface for a 402 —
            # the fire is skipped exactly like an inactive flow.
            await self._audit_fire_skip(
                workspace_id, flow_id, trigger=trigger_type, action="budget.kill_switch"
            )
            if trigger_id is not None:
                await self.record_trigger_state(workspace_id, trigger_id, status="skipped")
            return None
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            flow = (
                await conn.execute(
                    text(
                        "SELECT f.task_queue, f.is_active, f.flow_type, v.version"
                        " FROM flows f JOIN flow_versions v ON v.id = f.active_version_id"
                        " WHERE f.id = :id"
                    ),
                    {"id": flow_id},
                )
            ).first()
            if flow is None or not flow.is_active:
                if trigger_id is not None:
                    # Deregistration cascades the state row away, so this
                    # usually matches nothing — harmless, and it does record the
                    # window where the flow is unpublished but still registered.
                    await write_trigger_state(conn, trigger_id, status="skipped")
                return None
            if str(flow.flow_type) == "crew":
                # Belt-and-braces: a crew never registers a schedule, so this
                # only fires for an out-of-band row — refuse rather than start a
                # PipelineWorkflow, recording the reason on the health row.
                if trigger_id is not None:
                    await write_trigger_state(
                        conn, trigger_id, status="refused", error=CREW_TRIGGER_REFUSED
                    )
                return None
            # Concurrent-run quota, in the INSERT's own transaction
            # (advisory-lock exact). A replayed fire whose original run is
            # still live counts toward the cap — hand the original back
            # instead of skipping, or the queued row would never be started.
            if await concurrency_exceeded(conn, workspace_id):
                existing = (
                    await conn.execute(
                        text("SELECT id FROM runs WHERE idempotency_key = :key"),
                        {"key": idempotency_key},
                    )
                ).first()
                if existing is not None:
                    return TriggeredRun(
                        run_id=str(existing.id),
                        flow_version=int(flow.version),
                        task_queue=str(flow.task_queue),
                    )
                # fresh fire over the cap: fall through to the skip + audit
            else:
                run_id = str(uuid7())
                try:
                    async with conn.begin_nested():
                        # Inside the nested block so a replayed fire
                        # rolls the row back with the duplicate INSERT.
                        await admit_run(
                            conn,
                            NewRun(
                                id=run_id,
                                workspace_id=workspace_id,
                                flow_id=flow_id,
                                flow_version=int(flow.version),
                                trigger_type=trigger_type,
                                idempotency_key=idempotency_key,
                            ),
                            audit=RunAudit(),
                        )
                        if trigger_id is not None:
                            # Health, in the nested block for the same
                            # reason as the audit: a replayed fire rolls it back
                            # with the duplicate INSERT, so `fired_count` counts
                            # fires, not activity attempts.
                            await write_trigger_state(conn, trigger_id, status="ok", fired_delta=1)
                except IntegrityError:  # replayed fire: hand back the original run
                    existing = (
                        await conn.execute(
                            text("SELECT id FROM runs WHERE idempotency_key = :key"),
                            {"key": idempotency_key},
                        )
                    ).first()
                    if existing is None:
                        raise
                    run_id = str(existing.id)
                return TriggeredRun(
                    run_id=run_id,
                    flow_version=int(flow.version),
                    task_queue=str(flow.task_queue),
                )
        # Over the cap with no replay to hand back: skip + audit, exactly
        # like the budget kill-switch (its own best-effort transaction).
        await self._audit_fire_skip(
            workspace_id, flow_id, trigger=trigger_type, action="run.concurrency_skip"
        )
        if trigger_id is not None:
            await self.record_trigger_state(workspace_id, trigger_id, status="skipped")
        return None

    async def create_error_run(
        self, workspace_id: str, flow_id: str, *, failed_run_id: str, idempotency_key: str
    ) -> TriggeredRun | None:
        """Error workflows: one queued `trigger_type='error'` run of the
        handler flow. Published is enough — unlike triggered runs the handler
        needs no active trigger registration — but it must be a pipeline (the
        error payload arrives as trigger items). Skips (never fails) on an
        unpublished/non-pipeline handler, when the budget kill-switch is on,
        when the concurrent-run quota is reached, and when the failed
        run was itself an error run (no cascades). Idempotent per
        `idempotency_key` like `create_triggered_run`."""
        if await self.budget_exceeded(workspace_id):
            await self._audit_fire_skip(
                workspace_id, flow_id, trigger="error", action="budget.kill_switch"
            )
            return None
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            failed = (
                await conn.execute(
                    text("SELECT trigger_type FROM runs WHERE id = :id"),
                    {"id": failed_run_id},
                )
            ).first()
            if failed is not None and str(failed.trigger_type) == "error":
                return None
            flow = (
                await conn.execute(
                    text(
                        "SELECT f.task_queue, f.flow_type, v.version"
                        " FROM flows f JOIN flow_versions v ON v.id = f.active_version_id"
                        " WHERE f.id = :id"
                    ),
                    {"id": flow_id},
                )
            ).first()
            if flow is None or str(flow.flow_type) != "pipeline":
                return None
            # Concurrent-run quota — same shape as `create_triggered_run`:
            # a replayed dispatch hands back its still-live original run; a
            # fresh dispatch over the cap is skipped (audited below).
            if await concurrency_exceeded(conn, workspace_id):
                existing = (
                    await conn.execute(
                        text("SELECT id FROM runs WHERE idempotency_key = :key"),
                        {"key": idempotency_key},
                    )
                ).first()
                if existing is not None:
                    return TriggeredRun(
                        run_id=str(existing.id),
                        flow_version=int(flow.version),
                        task_queue=str(flow.task_queue),
                    )
                # fresh dispatch over the cap: fall through to the skip + audit
            else:
                run_id = str(uuid7())
                try:
                    async with conn.begin_nested():
                        await admit_run(
                            conn,
                            NewRun(
                                id=run_id,
                                workspace_id=workspace_id,
                                flow_id=flow_id,
                                flow_version=int(flow.version),
                                trigger_type="error",
                                idempotency_key=idempotency_key,
                            ),
                            audit=RunAudit(metadata={"failed_run_id": failed_run_id}),
                        )
                except IntegrityError:  # replayed dispatch: hand back the original run
                    existing = (
                        await conn.execute(
                            text("SELECT id FROM runs WHERE idempotency_key = :key"),
                            {"key": idempotency_key},
                        )
                    ).first()
                    if existing is None:
                        raise
                    run_id = str(existing.id)
                return TriggeredRun(
                    run_id=run_id,
                    flow_version=int(flow.version),
                    task_queue=str(flow.task_queue),
                )
        await self._audit_fire_skip(
            workspace_id, flow_id, trigger="error", action="run.concurrency_skip"
        )
        return None

    async def create_polled_run(
        self,
        workspace_id: str,
        flow_id: str,
        trigger_id: str,
        *,
        specs: list[PolledRunSpec],
        cursor: dict[str, Any],
        seen_keys: list[str],
        sample: dict[str, Any] | None,
        error: str | None = None,
        filtered_delta: int = 0,
    ) -> list[TriggeredRun] | None:
        """Exactly-once core: the fire's run row(s) and the
        `trigger_state` cursor/dedupe advance commit in one nested transaction,
        so a crash leaves either "not fired" (cursor unmoved → the retry
        re-fires) or "fired and advanced" (the runs exist → recovered via
        `poll_fire_runs`). Same admission gate order as `create_triggered_run`.
        Trigger items were already persisted at each spec's `input_ref`."""
        if not specs:
            return None
        if await self.budget_exceeded(workspace_id):
            await self._audit_fire_skip(
                workspace_id, flow_id, trigger="polling", action="budget.kill_switch"
            )
            await self.record_trigger_state(workspace_id, trigger_id, status="skipped")
            return None
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            flow = (
                await conn.execute(
                    text(
                        "SELECT f.task_queue, f.is_active, f.flow_type, v.version"
                        " FROM flows f JOIN flow_versions v ON v.id = f.active_version_id"
                        " WHERE f.id = :id"
                    ),
                    {"id": flow_id},
                )
            ).first()
            if flow is None or not flow.is_active:
                # Deactivated between the fire and the fetch — skip (the orphan
                # run is never created; the cursor does not advance).
                await write_trigger_state(conn, trigger_id, status="skipped")
                return None
            if str(flow.flow_type) == "crew":
                # Belt-and-braces: a crew never registers a poll — refuse an
                # out-of-band fire rather than start a PipelineWorkflow.
                await write_trigger_state(
                    conn, trigger_id, status="refused", error=CREW_TRIGGER_REFUSED
                )
                return None
            if await concurrency_exceeded(conn, workspace_id):
                replay = await self._poll_fire_runs_in_tx(conn, specs, flow)
                if replay is not None:
                    return replay  # replayed fire at the cap: hand its runs back
                # fresh fire over the cap: fall through to the skip + audit below
            else:
                try:
                    async with conn.begin_nested():
                        results = [
                            await self._insert_polled_run(conn, workspace_id, flow_id, flow, spec)
                            for spec in specs
                        ]
                        # Atomic with the run rows: advancing the cursor and the
                        # run creation are one commit — the exactly-once seam.
                        # `error`/`filtered_delta` ride along: a fire
                        # that started runs can still have dropped items, or let
                        # them through because its filter is broken.
                        await write_trigger_state(
                            conn,
                            trigger_id,
                            status="ok",
                            cursor=cursor,
                            seen_keys=seen_keys,
                            sample=sample,
                            error=error,
                            fired_delta=len(specs),
                            filtered_delta=filtered_delta,
                        )
                    return results
                except IntegrityError:  # replayed fire: hand back the committed runs
                    replay = await self._poll_fire_runs_in_tx(conn, specs, flow)
                    if replay is None:
                        raise
                    return replay
        await self._audit_fire_skip(
            workspace_id, flow_id, trigger="polling", action="run.concurrency_skip"
        )
        await self.record_trigger_state(workspace_id, trigger_id, status="skipped")
        return None

    async def _insert_polled_run(
        self, conn: AsyncConnection, workspace_id: str, flow_id: str, flow: Any, spec: PolledRunSpec
    ) -> TriggeredRun:
        """One `trigger_type='polling'` run row + its audit, inside the
        caller's nested transaction. The pre-generated `run_id` keys the trigger
        items at `input_ref`; `idempotency_key` makes a retry converge."""
        await admit_run(
            conn,
            NewRun(
                id=spec.run_id,
                workspace_id=workspace_id,
                flow_id=flow_id,
                flow_version=int(flow.version),
                trigger_type="polling",
                idempotency_key=spec.idempotency_key,
                input_ref=spec.input_ref,
            ),
            audit=RunAudit(),
        )
        return TriggeredRun(
            run_id=spec.run_id,
            flow_version=int(flow.version),
            task_queue=str(flow.task_queue),
        )

    async def _poll_fire_runs_in_tx(
        self, conn: AsyncConnection, specs: list[PolledRunSpec], flow: Any
    ) -> list[TriggeredRun] | None:
        """The fire's runs if *all* of them already exist (a full replay);
        None when none/some do (a fresh fire, or a partial write to re-raise)."""
        rows = (
            await conn.execute(
                text("SELECT id, idempotency_key FROM runs WHERE idempotency_key = ANY(:keys)"),
                {"keys": [spec.idempotency_key for spec in specs]},
            )
        ).all()
        by_key = {str(row.idempotency_key): str(row.id) for row in rows}
        if len(by_key) != len(specs):
            return None
        return [
            TriggeredRun(
                run_id=by_key[spec.idempotency_key],
                flow_version=int(flow.version),
                task_queue=str(flow.task_queue),
            )
            for spec in specs
        ]

    async def load_poll_trigger(self, workspace_id: str, trigger_id: str) -> PolledTrigger | None:
        """See RunStore.load_poll_trigger — trigger config joined to its durable
        `trigger_state` row, under workspace context."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT t.config, t.enabled, ts.cursor, ts.seen_keys"
                        " FROM triggers t JOIN trigger_state ts ON ts.trigger_id = t.id"
                        " WHERE t.id = :tid"
                    ),
                    {"tid": trigger_id},
                )
            ).first()
        if row is None:
            return None
        return PolledTrigger(
            config=dict(row.config or {}),
            enabled=bool(row.enabled),
            cursor=dict(row.cursor or {}),
            seen_keys=list(row.seen_keys or []),
        )

    async def poll_fire_runs(
        self, workspace_id: str, *, idempotency_prefix: str
    ) -> list[TriggeredRun]:
        """Recovery: the runs already committed for one fire (idempotency
        keys begin `poll:{workflow_id}:`), in stable order — hand back rather
        than re-fetch against the advanced cursor. A fire's key indices are
        bounded by `PER_ITEM_RUN_CAP`, so the exact candidate keys are
        enumerable — an `= ANY` the unique (workspace_id, idempotency_key)
        index serves, where a `LIKE prefix%` scan would not (exact
        matching also makes wildcard widening impossible by construction)."""
        keys = [f"{idempotency_prefix}{index}" for index in range(PER_ITEM_RUN_CAP)]
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            rows = (
                await conn.execute(
                    text(
                        "SELECT r.id, r.flow_version, f.task_queue"
                        " FROM runs r JOIN flows f ON f.id = r.flow_id"
                        " WHERE r.idempotency_key = ANY(:keys)"
                        " ORDER BY r.idempotency_key"
                    ),
                    {"keys": keys},
                )
            ).all()
        return [
            TriggeredRun(
                run_id=str(row.id),
                flow_version=int(row.flow_version),
                task_queue=str(row.task_queue),
            )
            for row in rows
        ]

    async def record_trigger_state(
        self,
        workspace_id: str,
        trigger_id: str,
        *,
        status: str,
        cursor: dict[str, Any] | None = None,
        seen_keys: list[str] | None = None,
        sample: dict[str, Any] | None = None,
        error: str | None = None,
        filtered_delta: int = 0,
    ) -> None:
        """Health/dedupe write for a fire that created no run. Own
        best-effort transaction — a failed state write must never fail the
        fire."""
        try:
            async with self._engine.begin() as conn:
                await self._begin(conn, workspace_id)
                await write_trigger_state(
                    conn,
                    trigger_id,
                    status=status,
                    cursor=cursor,
                    seen_keys=seen_keys,
                    sample=sample,
                    error=error,
                    filtered_delta=filtered_delta,
                )
        except Exception:
            logger.warning("trigger_state health write failed", exc_info=True)


class PostgresPluginGate:
    """`PluginGate` backed by `workspace_plugins`: the plugins a
    workspace has explicitly disabled. Read once per step by the worker so an
    in-flight run stops using a node whose plugin was turned off mid-run. The
    single-column read runs under the RLS tenant context, like every other
    engine query."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def disabled_plugins(self, workspace_id: str) -> frozenset[str]:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            rows = (
                await conn.execute(
                    text(
                        "SELECT plugin_name FROM workspace_plugins"
                        " WHERE workspace_id = :ws AND enabled = false"
                    ),
                    {"ws": workspace_id},
                )
            ).all()
        return frozenset(str(row.plugin_name) for row in rows)


def _as_json(value: Mapping[str, Any] | Sequence[Any]) -> str:
    # A sequence as well as a mapping since (F): `run_steps.logs` is a JSON
    # array of lines, and every other jsonb column here is an object.
    return json.dumps(value)

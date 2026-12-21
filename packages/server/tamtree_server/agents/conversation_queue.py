"""The conversation message queue (chat midturn message, planning).

A chat turn is its own run. Before this, a message that arrived while a turn
was still running went to that turn's workflow as a signal it had no place to
put, and the caller got that turn's run id back. Now every message is a
`conversation_messages` row (migration 1793300000), and routing hands it to
exactly one of three places:

- **resumed**: a crew parked on a person accepts it as the `send_human_input`
  Update, and it answers the running turn;
- **started**: no workflow is live, so it starts a fresh turn;
- **queued**: the crew is busy, closing, or didn't answer in time, so it waits
  as `pending` behind a pre-created `queued` run, which `advance_conversation`
  starts when the turn in front of it ends.

Routing and advancing run inside the caller's transaction, under the `FOR
UPDATE` on the conversation row that routing already takes. That lock is the
only serialization, and it is per conversation. A turn to start is decided
and recorded under the lock (the pointer, the message's `started` or `queued`
disposition) and returned as a `TurnStart`; the caller starts it only after
the transaction commits. Starting waits on Temporal (up to `UPDATE_TIMEOUT`
when the runs queue is backlogged), and holding the lock and a pooled
connection across that wait let a worker backlog exhaust the API's pool.
A start that never happens, because the process died between commit and
start, leaves exactly what the sweeper recovers (design).

Only the consumer marks a message `delivered` — the turn's start or resume
activity, in a compare-and-swap from `pending` — never routing. That is what
makes the ambiguous Update timeout safe (design).
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import SEND_HUMAN_INPUT_UPDATE, CrewRunInput, CrewWorkflow, HumanMessage
from tamtree_engine.lifecycle import TERMINAL_STATUSES
from tamtree_engine.models import ExpiredMessage, StrandedConversation
from tamtree_kernel.ids import uuid7
from temporalio.client import (
    Client,
    WithStartWorkflowOperation,
    WorkflowUpdateFailedError,
    WorkflowUpdateRPCTimeoutOrCancelledError,
    WorkflowUpdateStage,
)
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.service import RPCError, RPCStatusCode

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.runs.run_admission import start_run

logger = logging.getLogger("tamtree.conversation_queue")

# Design, confirmed 2026-11-05: at most this many messages wait behind a
# conversation's running turn. The one cap bounds every per-conversation cost.
QUEUE_MAX = 5
# How long routing waits on a live crew's answer to the Update, holding the
# conversation's row lock. A timeout queues the message (design).
UPDATE_TIMEOUT = timedelta(seconds=2)

Disposition = Literal["started", "resumed", "queued"]


@dataclass(frozen=True)
class TurnStart:
    """A turn decided and recorded under the conversation's lock, for
    `start_crew_turn` to start once that transaction has committed."""

    run_id: str
    flow_id: str
    flow_version: int
    workspace_id: str
    conversation_id: str
    end_user_id: Any
    preview_untrusted: bool
    task_queue: str
    message: HumanMessage
    message_id: str


@dataclass(frozen=True)
class RoutedMessage:
    """What routing did with one message: the run that answers it, the
    message's own id, and which of the three paths it took. `start` is the
    turn the caller starts after commit (`start_routed_turn`), if any."""

    run_id: str
    message_id: str
    disposition: Disposition
    start: TurnStart | None = field(default=None, compare=False)


def crew_workflow_id(conversation_id: str, run_id: str) -> str:
    """The deterministic workflow id for a conversation's turn."""
    return f"conv-{conversation_id}-{run_id}"


async def find_routed(
    conn: AsyncConnection, conversation_id: str, client_message_id: str
) -> RoutedMessage | None:
    """A retried POST (same `client_message_id`) gets the first outcome back
    rather than a second turn."""
    row = (
        await conn.execute(
            text(
                "SELECT id, run_id, disposition FROM conversation_messages"
                " WHERE conversation_id = :c AND client_message_id = :k"
            ),
            {"c": conversation_id, "k": client_message_id},
        )
    ).first()
    if row is None:
        return None
    if row.run_id is None or row.disposition is None:
        # The run it answered has since been deleted (retention); there is
        # no outcome left to replay, and a second turn would be a duplicate.
        raise ApiError(409, "conflict", f"message {client_message_id} was already handled")
    return RoutedMessage(
        run_id=str(row.run_id), message_id=str(row.id), disposition=row.disposition
    )


async def count_queued(conn: AsyncConnection, conversation_id: str) -> int:
    """Messages waiting behind the conversation's turn: `pending` with a
    queued run. A started or resumed message is pending only until its turn
    consumes it, so it is not part of the queue."""
    return int(
        (
            await conn.execute(
                text(
                    "SELECT count(*) FROM conversation_messages"
                    " WHERE conversation_id = :c AND status = 'pending'"
                    " AND disposition = 'queued'"
                ),
                {"c": conversation_id},
            )
        ).scalar_one()
    )


async def insert_message(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    conversation_id: str,
    message: HumanMessage,
    client_message_id: str | None,
) -> str:
    """Record the message as `pending`, at the conversation's next `seq`."""
    seq = (
        await conn.execute(
            text(
                "UPDATE conversations SET next_message_seq = next_message_seq + 1"
                " WHERE id = :id RETURNING next_message_seq - 1"
            ),
            {"id": conversation_id},
        )
    ).scalar_one()
    message_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO conversation_messages"
            " (id, workspace_id, conversation_id, seq, client_message_id, kind, payload)"
            " VALUES (:id, :ws, :c, :seq, :k, :kind, CAST(:payload AS jsonb))"
        ),
        {
            "id": message_id,
            "ws": workspace_id,
            "c": conversation_id,
            "seq": seq,
            "k": client_message_id,
            "kind": "decision" if message.decision is not None else "message",
            "payload": message.model_dump_json(),
        },
    )
    return message_id


async def settle(
    conn: AsyncConnection, message_id: str, *, disposition: Disposition, run_id: str
) -> RoutedMessage:
    """Record how routing handled the message and which run answers it."""
    await conn.execute(
        text("UPDATE conversation_messages SET disposition = :d, run_id = :r WHERE id = :id"),
        {"d": disposition, "r": run_id, "id": message_id},
    )
    return RoutedMessage(run_id=run_id, message_id=message_id, disposition=disposition)


# (design): False once this process has met a Temporal cluster with no
# Update-with-Start (a BYO server older than the bundled 1.28, or one with
# `frontend.enableExecuteMultiOperation` off). Turns then start the old way.
_update_with_start = True


def _without_update_with_start(error: RPCError) -> bool:
    return error.status == RPCStatusCode.UNIMPLEMENTED or "multioperation" in str(error).lower()


async def start_routed_turn(temporal: Client | None, routed: RoutedMessage) -> None:
    """Start the turn routing decided on, if it decided on one. Call after
    the routing transaction commits: every caller of
    `route_conversation_message` does (a guard test checks it)."""
    if routed.start is None:
        return
    if temporal is None:  # routing refuses to run without it
        raise ApiError(500, "internal", "temporal is unavailable")
    await start_crew_turn(temporal, routed.start)


async def start_crew_turn(temporal: Client, start: TurnStart) -> str:
    """Start the `CrewWorkflow` that answers `start.message` as run
    `start.run_id`, and return its workflow id. Never inside the transaction
    that recorded the turn (see the module docstring).

     (design): one Update-with-Start call, so a turn's first message
    enters the crew through `send_human_input` like every other message. It
    is idempotent by construction — the workflow id is deterministic per run
    (`USE_EXISTING` attaches a retry, or an advance racing the sweeper, to the
    workflow already running) and the update id is the message id. It
    returns once the crew has accepted the message, or after
    `UPDATE_TIMEOUT`; either way the turn reads the message from Postgres if
    the Update never lands, and the caller has already committed the pointer
    the sweeper recovers a start that never happened by."""
    global _update_with_start
    run_id, conversation_id, message = start.run_id, start.conversation_id, start.message
    message_id, end_user_id, task_queue = start.message_id, start.end_user_id, start.task_queue
    workflow_id = crew_workflow_id(conversation_id, run_id)
    turn = CrewRunInput(
        run_id=run_id,
        flow_id=start.flow_id,
        flow_version=start.flow_version,
        workspace_id=start.workspace_id,
        conversation_id=conversation_id,
        # An end-user identity (a real customer channel) or the
        # editor-preview marker makes the run untrusted-channel; API-key
        # traffic is trusted.
        untrusted_channel=end_user_id is not None or start.preview_untrusted,
        # Carry the end user so the crew recalls their memory (block ⑤)
        # and extraction runs at finalize.
        end_user_id=str(end_user_id) if end_user_id is not None else None,
        input_message_id=message_id,
    )
    if _update_with_start:
        operation = WithStartWorkflowOperation(
            CrewWorkflow.run,
            turn,
            id=workflow_id,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            task_queue=task_queue,
        )
        try:
            await temporal.start_update_with_start_workflow(
                SEND_HUMAN_INPUT_UPDATE,
                message,
                id=message_id,
                start_workflow_operation=operation,
                wait_for_stage=WorkflowUpdateStage.ACCEPTED,
                rpc_timeout=UPDATE_TIMEOUT,
            )
            return workflow_id
        except WorkflowUpdateRPCTimeoutOrCancelledError:
            return workflow_id  # the turn falls back to Postgres (design)
        except WorkflowUpdateFailedError:
            # A fresh run's crew has no reason to refuse its first message.
            # The turn still has it: it reads it from Postgres after the wait.
            logger.error("turn %s refused its first message %s", run_id, message_id)
            return workflow_id
        except RPCError as error:
            if not _without_update_with_start(error):
                raise
            _update_with_start = False
            logger.warning(
                "Temporal has no Update-with-Start (%s); chat turns start without it."
                " Upgrade the cluster, or enable frontend.enableExecuteMultiOperation.",
                error,
            )
    await start_run(
        temporal,
        CrewWorkflow.run,
        # Scenario 3: if the thread holds a pending interrupt from a
        # torn-down workflow, the fresh workflow resumes it with this.
        turn.model_copy(update={"resume_value": message.resume_payload()}),
        run_id=run_id,
        task_queue=task_queue,
        workflow_id=workflow_id,
    )
    return workflow_id


async def advance_conversation(
    conn: AsyncConnection,
    conversation_id: str,
    *,
    expected_workflow_id: str | None,
) -> TurnStart | None:
    """Make the conversation's oldest queued turn the current one, or clear
    its pointer when nothing is waiting (design). Returns the turn for the
    caller to start once this transaction commits (`start_crew_turn`).

    A compare-and-swap on the pointer: if it no longer names
    `expected_workflow_id`, another advance or a message already moved it,
    and this does nothing. A queued message whose run was cancelled is retired
    on the way past.
    """
    conversation = (
        await conn.execute(
            text(
                "SELECT current_workflow_id, end_user_id, preview_untrusted"
                " FROM conversations WHERE id = :id FOR UPDATE"
            ),
            {"id": conversation_id},
        )
    ).first()
    if conversation is None or conversation.current_workflow_id != expected_workflow_id:
        return None
    while True:
        queued = (
            await conn.execute(
                text(
                    "SELECT m.id, m.payload, r.id AS run_id, r.status, r.workspace_id,"
                    " r.flow_id, r.flow_version, f.task_queue"
                    " FROM conversation_messages m"
                    " LEFT JOIN runs r ON r.id = m.run_id"
                    " LEFT JOIN flows f ON f.id = r.flow_id"
                    " WHERE m.conversation_id = :c AND m.status = 'pending'"
                    # A `started` message is here only when its start never
                    # reached Temporal (design): the sweeper's case.
                    " AND m.disposition IN ('queued', 'started')"
                    " ORDER BY m.seq LIMIT 1"
                ),
                {"c": conversation_id},
            )
        ).first()
        if queued is None:
            await conn.execute(
                text(
                    "UPDATE conversations SET current_workflow_id = NULL, updated_at = now()"
                    " WHERE id = :id"
                ),
                {"id": conversation_id},
            )
            return None
        if queued.run_id is None or queued.status in TERMINAL_STATUSES:
            # The person cancelled the queued turn before it could start. (A
            # run already `running` is this advance's own retry after the
            # start landed: start it again, which is a no-op.)
            await conn.execute(
                text(
                    "UPDATE conversation_messages"
                    " SET status = 'cancelled', status_reason = 'run_cancelled'"
                    " WHERE id = :id"
                ),
                {"id": queued.id},
            )
            continue
        run_id = str(queued.run_id)
        # The pointer first, so a start that never reaches Temporal leaves a
        # conversation the sweeper can see and finish (design).
        await conn.execute(
            text(
                "UPDATE conversations SET current_workflow_id = :workflow_id,"
                " last_active_at = now(), updated_at = now() WHERE id = :id"
            ),
            {"workflow_id": crew_workflow_id(conversation_id, run_id), "id": conversation_id},
        )
        return TurnStart(
            run_id=run_id,
            flow_id=str(queued.flow_id),
            flow_version=int(queued.flow_version),
            workspace_id=str(queued.workspace_id),
            conversation_id=conversation_id,
            end_user_id=conversation.end_user_id,
            preview_untrusted=conversation.preview_untrusted,
            task_queue=str(queued.task_queue),
            message=HumanMessage.model_validate(queued.payload),
            message_id=str(queued.id),
        )


class PgConversationQueueSweeper:
    """Chat midturn message: `ConversationQueueSweeper` over Postgres, for
    the tamtree-system sweep (design). `conversation_messages` carries FORCE
    RLS, so there is no global scan: it reads per workspace off the
    `workspaces` root, as the KB re-sync and trace-retention sweeps do. Each
    read is the partial `pending` index, which holds only what is waiting.

    Every query also names its workspace, rather than trusting RLS alone: on a
    connection that bypasses it (the schema owner, a single-superuser dev box)
    each pass would otherwise see every workspace's rows and stamp them with
    the wrong one."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def _workspaces(self) -> list[str]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(text("SELECT id FROM workspaces ORDER BY id"))).all()
        return [str(row.id) for row in rows]

    async def _scoped(self, conn: AsyncConnection, workspace_id: str) -> None:
        await set_tenant(conn, workspace_id)

    async def expire_waiting(self, *, older_than_s: int, limit: int) -> list[ExpiredMessage]:
        """Expire up to `limit` queued messages older than `older_than_s`,
        oldest first across all workspaces. Choosing first and then expiring,
        rather than expiring workspace by workspace until `limit`, is what
        keeps a workspace with a large backlog from starving every workspace
        after it, the way `stranded` already orders its work."""
        due: list[tuple[Any, str, str]] = []
        for workspace_id in await self._workspaces():
            async with self._engine.begin() as conn:
                await self._scoped(conn, workspace_id)
                rows = (
                    await conn.execute(
                        text(
                            "SELECT id, created_at FROM conversation_messages"
                            " WHERE workspace_id = :ws AND status = 'pending'"
                            " AND disposition = 'queued'"
                            " AND created_at < now() - make_interval(secs => :age)"
                            " ORDER BY created_at LIMIT :limit"
                        ),
                        {"ws": workspace_id, "age": older_than_s, "limit": limit},
                    )
                ).all()
            due.extend((row.created_at, workspace_id, str(row.id)) for row in rows)
        due.sort(key=lambda item: item[0])
        chosen: dict[str, list[str]] = {}
        for _, workspace_id, message_id in due[:limit]:
            chosen.setdefault(workspace_id, []).append(message_id)

        expired: list[ExpiredMessage] = []
        for workspace_id, message_ids in chosen.items():
            async with self._engine.begin() as conn:
                await self._scoped(conn, workspace_id)
                # Re-checked in the UPDATE: a message delivered or cancelled
                # since it was chosen is left alone.
                runs = (
                    await conn.execute(
                        text(
                            "UPDATE conversation_messages"
                            " SET status = 'expired', status_reason = 'ttl'"
                            " WHERE workspace_id = :ws AND id = ANY(CAST(:ids AS uuid[]))"
                            " AND status = 'pending' AND disposition = 'queued'"
                            " RETURNING id, run_id"
                        ),
                        {"ws": workspace_id, "ids": message_ids},
                    )
                ).all()
                run_ids = [str(row.run_id) for row in runs if row.run_id is not None]
                if run_ids:
                    # Never started, so there is no usage to roll up: the
                    # same transition `tamtree_cancel_queued_turn` makes.
                    await conn.execute(
                        text(
                            "UPDATE runs SET status = 'cancelled', completed_at = now(),"
                            " updated_at = now()"
                            " WHERE id = ANY(CAST(:ids AS uuid[])) AND status = 'queued'"
                        ),
                        {"ids": run_ids},
                    )
            expired.extend(
                ExpiredMessage(
                    workspace_id=workspace_id, run_id=str(row.run_id), message_id=str(row.id)
                )
                for row in runs
                if row.run_id is not None
            )
        return expired

    async def stranded(self, *, older_than_s: int, limit: int) -> list[StrandedConversation]:
        found: list[tuple[Any, StrandedConversation]] = []
        for workspace_id in await self._workspaces():
            async with self._engine.begin() as conn:
                await self._scoped(conn, workspace_id)
                rows = (
                    await conn.execute(
                        text(
                            "SELECT c.id, c.current_workflow_id, min(m.created_at) AS oldest"
                            " FROM conversation_messages m"
                            " JOIN conversations c ON c.id = m.conversation_id"
                            " WHERE m.workspace_id = :ws AND m.status = 'pending'"
                            " AND m.disposition IN ('queued', 'started')"
                            " AND m.created_at < now() - make_interval(secs => :age)"
                            " GROUP BY c.id, c.current_workflow_id"
                            " ORDER BY oldest LIMIT :limit"
                        ),
                        {"ws": workspace_id, "age": older_than_s, "limit": limit},
                    )
                ).all()
            found.extend(
                (
                    row.oldest,
                    StrandedConversation(
                        workspace_id=workspace_id,
                        conversation_id=str(row.id),
                        pointer=row.current_workflow_id,
                    ),
                )
                for row in rows
            )
        # Oldest first across workspaces, so a busy tenant can't starve a
        # quiet one by sorting first.
        found.sort(key=lambda item: item[0])
        return [conversation for _, conversation in found[:limit]]

    async def recover(self, conversation: StrandedConversation, *, temporal: Client) -> str | None:
        async with self._engine.begin() as conn:
            await self._scoped(conn, conversation.workspace_id)
            turn = await advance_conversation(
                conn, conversation.conversation_id, expected_workflow_id=conversation.pointer
            )
        if turn is None:
            return None
        await start_crew_turn(temporal, turn)
        return turn.run_id

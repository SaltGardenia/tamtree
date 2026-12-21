"""Chat midturn message: routing records every message, then resumes a
parked crew, starts a fresh turn, or queues behind the running one (design),
and `advance_conversation` starts the oldest
queued turn.

`test_conversations.py` drives the real vertical through a Temporal test
server. These drive `route_conversation_message` directly against Postgres
with a Temporal double, because each path hangs on one Temporal outcome —
accepted, busy, timed out, no handler, gone — that a live worker can't be made
to produce on demand.
"""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import CONVERSATION_BUSY, HumanMessage, InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.ids import uuid7
from tamtree_server.agents import conversation_queue
from tamtree_server.agents.conversation_queue import (
    QUEUE_MAX,
    PgConversationQueueSweeper,
    advance_conversation,
    start_routed_turn,
)
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.v1.api import V1Deps, route_conversation_message
from temporalio.client import (
    Client,
    WorkflowUpdateFailedError,
    WorkflowUpdateRPCTimeoutOrCancelledError,
)
from temporalio.exceptions import ApplicationError
from temporalio.service import RPCError, RPCStatusCode

CREW = {
    "flow_type": "crew",
    "nodes": [{"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": {}}],
    "connections": [],
    "nodes_in_order": ["lead"],
}


def _gone() -> RPCError:
    return RPCError("workflow not found", RPCStatusCode.NOT_FOUND, b"")


class FakeHandle:
    def __init__(self, temporal: "FakeTemporal", workflow_id: str) -> None:
        self._temporal = temporal
        self._workflow_id = workflow_id

    async def execute_update(self, name: str, arg: Any, *, id: str, rpc_timeout: Any) -> None:
        self._temporal.updates.append((self._workflow_id, name, id))
        if self._temporal.update_error is not None:
            raise self._temporal.update_error

    async def signal(self, signal: Any, arg: Any) -> None:
        self._temporal.signals.append((self._workflow_id, arg))
        if self._temporal.signal_error is not None:
            raise self._temporal.signal_error


class FakeTemporal:
    """Answers every Update with `update_error` (None: accepted)."""

    def __init__(self) -> None:
        self.update_error: BaseException | None = None
        self.signal_error: BaseException | None = None
        self.update_with_start_error: BaseException | None = None
        self.updates: list[tuple[str, str, str]] = []
        self.signals: list[tuple[str, Any]] = []
        # (workflow id, CrewRunInput, the first message's Update arg or None).
        self.started: list[tuple[str, Any, Any]] = []
        # Called at the moment a turn starts, to look at the database then.
        self.on_start: Any = None

    def get_workflow_handle(self, workflow_id: str) -> FakeHandle:
        return FakeHandle(self, workflow_id)

    async def start_workflow(self, workflow: Any, arg: Any, *, id: str, task_queue: str) -> None:
        self.started.append((id, arg, None))

    async def start_update_with_start_workflow(
        self, update: str, arg: Any, *, id: str, start_workflow_operation: Any, **_: Any
    ) -> None:
        """A turn starts with its first message as the Update."""
        if self.on_start is not None:
            await self.on_start()
        if self.update_with_start_error is not None:
            raise self.update_with_start_error
        start = start_workflow_operation._start_workflow_input
        self.started.append((start.id, start.args[0], arg))
        self.updates.append((start.id, update, id))


class Chat:
    """One conversation on a draft crew, and the means to message it."""

    def __init__(self, engine: AsyncEngine, workspace_id: str, flow_id: str, cid: str) -> None:
        self.engine = engine
        self.workspace_id = workspace_id
        self.flow_id = flow_id
        self.id = cid
        self.temporal = FakeTemporal()
        self.client = cast(Client, self.temporal)
        self.deps = V1Deps(
            db=engine,
            registry=PluginRegistry(),
            workspace_id=workspace_id,
            temporal=self.client,
            object_store=InMemoryObjectStore(),
        )
        self.audit = WorkspaceContext(
            workspace_id=workspace_id, principal="user:tester", role="owner", scopes=["*"]
        )

    async def _scoped(self, conn: AsyncConnection) -> None:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": self.workspace_id}
        )

    async def send(self, content: str, *, client_message_id: str | None = None) -> Any:
        """What every caller does: route under the lock, commit, then start."""
        async with self.engine.begin() as conn:
            await self._scoped(conn)
            routed = await route_conversation_message(
                conn,
                self.deps,
                self.id,
                HumanMessage(content=content),
                self.audit,
                surface="studio",
                client_message_id=client_message_id,
            )
        await start_routed_turn(self.client, routed)
        return routed

    async def point_at_running_turn(self) -> str:
        """Bind the conversation to a turn that is still running."""
        run_id = str(uuid7())
        async with self.engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                    " trigger_type, conversation_id)"
                    " VALUES (:id, :ws, :flow, 0, 'running', 'chat', :c)"
                ),
                {"id": run_id, "ws": self.workspace_id, "flow": self.flow_id, "c": self.id},
            )
            await conn.execute(
                text("UPDATE conversations SET current_workflow_id = :wf WHERE id = :id"),
                {"wf": f"conv-{self.id}-{run_id}", "id": self.id},
            )
        return run_id

    async def pointer(self) -> str | None:
        async with self.engine.connect() as conn:
            pointer = (
                await conn.execute(
                    text("SELECT current_workflow_id FROM conversations WHERE id = :id"),
                    {"id": self.id},
                )
            ).scalar_one()
        return str(pointer) if pointer is not None else None

    async def messages(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return list(
                (
                    await conn.execute(
                        text(
                            "SELECT id, seq, status, disposition, run_id, payload"
                            " FROM conversation_messages WHERE conversation_id = :c ORDER BY seq"
                        ),
                        {"c": self.id},
                    )
                ).all()
            )

    async def run_status(self, run_id: str) -> str:
        async with self.engine.connect() as conn:
            status = (
                await conn.execute(text("SELECT status FROM runs WHERE id = :id"), {"id": run_id})
            ).scalar_one()
        return str(status)


@pytest.fixture
async def chat(admin_engine: AsyncEngine) -> AsyncIterator[Chat]:
    yield await _new_chat(admin_engine)


async def _new_chat(admin_engine: AsyncEngine) -> Chat:
    """A conversation on a draft crew, in a workspace of its own."""
    ws_id, flow_id, cid = (str(uuid.uuid4()) for _ in range(3))
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"queue-{ws_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " draft_definition)"
                " VALUES (:id, :ws, 'crew', 'crew', 'tq-crew', CAST(:d AS jsonb))"
            ),
            {"id": flow_id, "ws": ws_id, "d": json.dumps(CREW)},
        )
        await conn.execute(
            text(
                "INSERT INTO conversations (id, workspace_id, flow_id, preview_untrusted)"
                " VALUES (:id, :ws, :flow, false)"
            ),
            {"id": cid, "ws": ws_id, "flow": flow_id},
        )
    return Chat(admin_engine, ws_id, flow_id, cid)


def _busy() -> WorkflowUpdateFailedError:
    return WorkflowUpdateFailedError(ApplicationError("crew is busy", type=CONVERSATION_BUSY))


async def test_a_turn_starts_only_after_routing_committed(chat: Chat) -> None:
    """Starting waits on Temporal, so it must not happen under the
    conversation's row lock: when the start reaches Temporal, the pointer and
    the message are already committed, visible from any other connection."""
    seen: list[Any] = []

    async def look() -> None:
        seen.append((await chat.pointer(), [m.disposition for m in await chat.messages()]))

    chat.temporal.on_start = look
    routed = await chat.send("Hello")

    assert seen == [(f"conv-{chat.id}-{routed.run_id}", ["started"])]


def test_every_routing_caller_starts_the_turn_after_commit() -> None:
    """`route_conversation_message` only decides; a caller that forgets
    `start_routed_turn` leaves every new turn to the sweeper. Each module
    that routes must also start."""
    from pathlib import Path

    import tamtree_server

    root = Path(tamtree_server.__file__).parent
    callers = [
        path
        for path in root.rglob("*.py")
        if "await route_conversation_message(" in path.read_text()
    ]
    assert callers, "no caller found: the guard is looking in the wrong place"
    missing = [p.name for p in callers if "start_routed_turn(" not in p.read_text()]
    assert missing == []


async def test_the_first_message_starts_a_turn(chat: Chat) -> None:
    routed = await chat.send("Hello")

    assert routed.disposition == "started"
    [(workflow_id, started, first)] = chat.temporal.started
    assert workflow_id == f"conv-{chat.id}-{routed.run_id}"
    # The message rides the Update-with-Start, under its own id.
    assert started.input_message_id == routed.message_id
    assert started.resume_value is None
    assert first.content == "Hello"
    assert chat.temporal.updates == [(workflow_id, "send_human_input", routed.message_id)]
    assert await chat.pointer() == workflow_id
    [message] = await chat.messages()
    assert (message.seq, message.status, message.disposition) == (1, "pending", "started")
    assert str(message.run_id) == routed.run_id
    assert message.payload["content"] == "Hello"


async def test_a_parked_crew_takes_the_message_as_an_update(chat: Chat) -> None:
    running = await chat.point_at_running_turn()

    routed = await chat.send("ORD-42")

    assert (routed.disposition, routed.run_id) == ("resumed", running)
    [(_, name, update_id)] = chat.temporal.updates
    assert (name, update_id) == ("send_human_input", routed.message_id)
    assert chat.temporal.started == []
    assert chat.temporal.signals == []


@pytest.mark.parametrize(
    "answer",
    [_busy, WorkflowUpdateRPCTimeoutOrCancelledError],
    ids=["busy", "update-timed-out"],
)
async def test_a_busy_crew_queues_the_message_as_the_next_turn(chat: Chat, answer: Any) -> None:
    running = await chat.point_at_running_turn()
    pointer = await chat.pointer()
    chat.temporal.update_error = answer()

    routed = await chat.send("how things")

    # Its own run, not the running turn's — and nothing started yet.
    assert routed.disposition == "queued"
    assert routed.run_id != running
    assert await chat.run_status(routed.run_id) == "queued"
    assert chat.temporal.started == []
    assert await chat.pointer() == pointer
    [message] = await chat.messages()
    assert (message.status, message.disposition) == ("pending", "queued")
    assert str(message.run_id) == routed.run_id


async def test_a_crew_without_the_update_handler_gets_the_signal(chat: Chat) -> None:
    """A workflow started before the handler shipped rejects the unknown
    Update; it gets the `human_input` signal it always did."""
    running = await chat.point_at_running_turn()
    chat.temporal.update_error = WorkflowUpdateFailedError(
        ApplicationError("Update handler for 'send_human_input' expected but not found")
    )

    routed = await chat.send("ORD-42")

    assert (routed.disposition, routed.run_id) == ("resumed", running)
    [(_, sent)] = chat.temporal.signals
    assert sent.content == "ORD-42"


async def test_a_stale_pointer_starts_a_fresh_turn(chat: Chat) -> None:
    await chat.point_at_running_turn()
    chat.temporal.update_error = _gone()

    routed = await chat.send("again")

    assert routed.disposition == "started"
    [(workflow_id, _, _)] = chat.temporal.started
    assert await chat.pointer() == workflow_id


async def test_a_dead_turn_with_messages_waiting_starts_the_oldest(chat: Chat) -> None:
    """The turn in front of a queued message died before its advance; the
    next message to arrive queues behind it and starts it."""
    await chat.point_at_running_turn()
    chat.temporal.update_error = _busy()
    first = await chat.send("first")
    chat.temporal.update_error = _gone()

    second = await chat.send("second")

    assert second.disposition == "queued"
    [(workflow_id, started, sent)] = chat.temporal.started
    assert workflow_id == f"conv-{chat.id}-{first.run_id}"
    assert started.input_message_id == first.message_id
    assert sent.content == "first"
    assert await chat.pointer() == workflow_id
    assert [(m.seq, str(m.run_id)) for m in await chat.messages()] == [
        (1, first.run_id),
        (2, second.run_id),
    ]


async def test_the_queue_holds_at_most_queue_max(chat: Chat) -> None:
    await chat.point_at_running_turn()
    chat.temporal.update_error = _busy()
    for n in range(QUEUE_MAX):
        await chat.send(f"message {n}")

    with pytest.raises(ApiError) as refused:
        await chat.send("one too many")

    assert (refused.value.status, refused.value.code) == (429, "conversation_queue_full")
    # The refused message left nothing behind.
    assert len(await chat.messages()) == QUEUE_MAX


async def test_a_retried_message_gets_its_first_outcome(chat: Chat) -> None:
    first = await chat.send("Hello", client_message_id="tab-1:1")

    again = await chat.send("Hello", client_message_id="tab-1:1")

    assert again == first
    assert len(chat.temporal.started) == 1
    assert len(await chat.messages()) == 1


async def test_advance_starts_the_next_turn_and_skips_a_cancelled_one(chat: Chat) -> None:
    await chat.point_at_running_turn()
    pointer = await chat.pointer()
    chat.temporal.update_error = _busy()
    cancelled = await chat.send("never mind")
    waiting = await chat.send("this one")
    async with chat.engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET status = 'cancelled' WHERE id = :id"), {"id": cancelled.run_id}
        )

    async with chat.engine.begin() as conn:
        turn = await advance_conversation(conn, chat.id, expected_workflow_id=pointer)

    assert turn is not None
    assert turn.run_id == waiting.run_id
    assert await chat.pointer() == f"conv-{chat.id}-{waiting.run_id}"
    statuses = [(m.status, str(m.run_id)) for m in await chat.messages()]
    assert statuses == [("cancelled", cancelled.run_id), ("pending", waiting.run_id)]


async def test_advance_clears_the_pointer_when_nothing_waits(chat: Chat) -> None:
    await chat.point_at_running_turn()
    pointer = await chat.pointer()

    async with chat.engine.begin() as conn:
        turn = await advance_conversation(conn, chat.id, expected_workflow_id=pointer)

    assert turn is None
    assert await chat.pointer() is None


async def test_advance_leaves_a_pointer_someone_else_moved(chat: Chat) -> None:
    await chat.point_at_running_turn()
    pointer = await chat.pointer()

    async with chat.engine.begin() as conn:
        turn = await advance_conversation(conn, chat.id, expected_workflow_id="conv-somebody-else")

    assert turn is None
    assert await chat.pointer() == pointer


async def _age(chat: Chat, message_id: str, seconds: int) -> None:
    async with chat.engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE conversation_messages"
                " SET created_at = now() - make_interval(secs => :s) WHERE id = :id"
            ),
            {"s": seconds, "id": message_id},
        )


async def test_the_sweep_expires_a_message_that_waited_past_the_ttl(chat: Chat) -> None:
    """A queued turn shouldn't wake up an hour later. It expires with its
    run; a message queued a moment ago is left alone."""
    await chat.point_at_running_turn()
    chat.temporal.update_error = _busy()
    stale = await chat.send("from this morning")
    fresh = await chat.send("just now")
    await _age(chat, stale.message_id, 3700)

    expired = await PgConversationQueueSweeper(chat.engine).expire_waiting(
        older_than_s=3600, limit=100
    )

    assert [(e.run_id, e.message_id) for e in expired] == [(stale.run_id, stale.message_id)]
    assert await chat.run_status(stale.run_id) == "cancelled"
    assert await chat.run_status(fresh.run_id) == "queued"
    assert [m.status for m in await chat.messages()] == ["expired", "pending"]


async def test_the_expiry_sweep_takes_the_oldest_first_across_workspaces(
    chat: Chat, admin_engine: AsyncEngine
) -> None:
    """A workspace with a backlog of expirable messages must not use up the
    sweep's whole batch while an older message in another workspace waits."""
    other = await _new_chat(admin_engine)
    for conversation in (chat, other):
        await conversation.point_at_running_turn()
        conversation.temporal.update_error = _busy()
    backlog = [await chat.send(f"backlog {n}") for n in range(3)]
    for routed in backlog:
        await _age(chat, routed.message_id, 2 * 3600)
    oldest = await other.send("from last month")
    await _age(other, oldest.message_id, 30 * 86400)

    expired = await PgConversationQueueSweeper(chat.engine).expire_waiting(
        older_than_s=3600, limit=1
    )

    assert [e.message_id for e in expired] == [oldest.message_id]
    assert await chat.run_status(backlog[0].run_id) == "queued"


async def test_the_sweep_finds_and_restarts_a_stranded_conversation(chat: Chat) -> None:
    """The turn in front of a waiting message ended without its advance.
    The sweep sees the message, and recovering it starts the waiting turn."""
    await chat.point_at_running_turn()
    pointer = await chat.pointer()
    chat.temporal.update_error = _busy()
    waiting = await chat.send("still here")
    await _age(chat, waiting.message_id, 60)
    sweeper = PgConversationQueueSweeper(chat.engine)

    stranded = await sweeper.stranded(older_than_s=30, limit=100)
    mine = [s for s in stranded if s.conversation_id == chat.id]
    assert [(s.workspace_id, s.pointer) for s in mine] == [(chat.workspace_id, pointer)]

    started = await sweeper.recover(mine[0], temporal=chat.client)

    assert started == waiting.run_id
    assert await chat.pointer() == f"conv-{chat.id}-{waiting.run_id}"


async def test_the_sweep_ignores_a_message_queued_a_moment_ago(chat: Chat) -> None:
    await chat.point_at_running_turn()
    chat.temporal.update_error = _busy()
    await chat.send("just now")

    stranded = await PgConversationQueueSweeper(chat.engine).stranded(older_than_s=30, limit=100)

    assert chat.id not in {s.conversation_id for s in stranded}


async def test_a_cluster_without_update_with_start_starts_turns_the_old_way(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compatibility: a BYO Temporal with no Update-with-Start gets the
    message as the workflow's `resume_value`, as before — once noticed, for
    every later turn in the process."""
    monkeypatch.setattr(conversation_queue, "_update_with_start", True)
    chat.temporal.update_with_start_error = RPCError(
        "ExecuteMultiOperation is not implemented", RPCStatusCode.UNIMPLEMENTED, b""
    )

    routed = await chat.send("Hello")

    assert routed.disposition == "started"
    [(_, started, first)] = chat.temporal.started
    assert (started.resume_value, first) == ("Hello", None)
    assert conversation_queue._update_with_start is False

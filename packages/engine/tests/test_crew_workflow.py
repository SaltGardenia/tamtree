"""`CrewWorkflow` implements the pseudocode exactly — segments
metered by `run_crew_segment`, human input via signal + parked
`wait_condition`, `timeout_default` on park timeout, Continue-As-New at 40
turns, and the delegation trace landing in `run_steps` through the
activity. The harness itself is faked behind the `SegmentRunner` seam;
its real implementation is exercised in `packages/ai`."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    CONVERSATION_BUSY,
    SEND_HUMAN_INPUT_UPDATE,
    TQ_DEFAULT,
    CrewActivities,
    CrewRunInput,
    CrewWorkflow,
    EngineSettings,
    HumanMessage,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    RunOutput,
    RuntimeContext,
    StepRecord,
    UsageTotals,
    WorkspaceHeavyLimiter,
)
from tamtree_engine.lifecycle import RunLifecycleStatus
from tamtree_engine.models import PrivacyEraseInput
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.jobs import PrivacyEraseWorkflow
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.api.enums.v1 import EventType
from temporalio.client import (
    Client,
    WithStartWorkflowOperation,
    WorkflowExecutionStatus,
    WorkflowFailureError,
    WorkflowUpdateFailedError,
    WorkflowUpdateStage,
)
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment

from .poll_store_stubs import PollStoreStubs


class AgentRootNode:
    """Registry stand-in for the crew's Agent root node (kind ai_root)."""

    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "test.agent_root",
            "display_name": "Agent",
            "description": "crew root",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [],
            "outputs": [{"name": "main"}],
            "params": [],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError("crew roots run through the harness, not execute()")


def crew_flow(**params: Any) -> FlowDefinition:
    return FlowDefinition.model_validate(
        {
            "flow_type": "crew",
            "nodes": [
                {"id": "lead", "type": "test.agent_root", "position": (0.0, 0.0), "params": params}
            ],
            "connections": [],
            "nodes_in_order": ["lead"],
        }
    )


class ScriptedRunner:
    """SegmentRunner double: plays back segment results in order and records
    every `CrewSegmentInput` dump it saw."""

    def __init__(self, script: list[dict[str, Any]]) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.extractions: list[dict[str, Any]] = []
        self.erased: list[tuple[str, list[str]]] = []

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[[], None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        heartbeat()
        self.calls.append(segment)
        if not self.script:
            raise AssertionError("segment script exhausted")
        return dict(self.script.pop(0))

    async def extract_memory(self, payload: dict[str, Any]) -> None:
        self.extractions.append(payload)

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        self.erased.append((workspace_id, conversation_ids))


class SpyRunStore(PollStoreStubs):
    def __init__(self) -> None:
        self.steps: list[StepRecord] = []
        self.transitions: list[tuple[str, RunLifecycleStatus]] = []
        self.cleared: list[tuple[str, str]] = []  # (conversation_id, workflow_id)
        self.output_refs: dict[str, str | None] = {}

    async def transition_run(
        self,
        workspace_id: str,
        run_id: str,
        status: RunLifecycleStatus,
        *,
        error: dict[str, str] | None = None,
        output_ref: str | None = None,
    ) -> None:
        self.transitions.append((run_id, status))
        self.output_refs[run_id] = output_ref

    async def record_step(self, record: StepRecord) -> None:
        self.steps.append(record)

    async def budget_exceeded(self, workspace_id: str) -> bool:
        return False  # no budget configured in these tests

    async def usage_totals(self, workspace_id: str, run_id: str) -> UsageTotals:
        return UsageTotals()

    async def spent_usd(self, workspace_id: str, run_id: str, *, step_prefix: str = "") -> float:
        return float(
            sum(
                step.cost_usd or 0
                for step in self.steps
                if step.run_id == run_id and step.node_id.startswith(step_prefix)
            )
        )

    async def clear_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str
    ) -> None:
        self.cleared.append((conversation_id, workflow_id))

    async def advance_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str, temporal: object
    ) -> str | None:
        # Nothing ever waits in this fake's queue: an advance clears the pointer.
        await self.clear_conversation(workspace_id, conversation_id, workflow_id=workflow_id)
        return None

    async def claim_queued_reply(
        self, workspace_id: str, conversation_id: str, *, run_id: str
    ) -> None:
        return None

    async def take_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> None:
        return None

    async def deliver_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> bool:
        return True

    async def create_triggered_run(
        self,
        workspace_id: str,
        flow_id: str,
        trigger_type: str,
        *,
        idempotency_key: str,
        trigger_id: str | None = None,
    ) -> None:
        return None

    async def create_error_run(
        self, workspace_id: str, flow_id: str, *, failed_run_id: str, idempotency_key: str
    ) -> None:
        return None


def _runtime(runner: ScriptedRunner, flow: FlowDefinition) -> tuple[RuntimeContext, SpyRunStore]:
    registry = PluginRegistry()
    root = AgentRootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    runs = SpyRunStore()
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({("flow-crew", 1): flow}),
        runs=runs,
        crew=runner,
    )
    return ctx, runs


RUN = CrewRunInput(
    run_id="run-crew-1",
    flow_id="flow-crew",
    flow_version=1,
    workspace_id="ws-1",
    conversation_id="conv-1",
)


@pytest.fixture(scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture
def client(env: WorkflowEnvironment) -> Client:
    return env.client


async def _execute(client: Client, ctx: RuntimeContext, run: CrewRunInput) -> RunOutput:
    async with create_worker(client, ctx, TQ_DEFAULT):
        return await client.execute_workflow(
            CrewWorkflow.run,
            run,
            id=f"wf-{run.run_id}",
            task_queue=TQ_DEFAULT,
        )


async def test_final_answer_finishes_the_run(client: Client) -> None:
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 3, "answer": "done"}])
    ctx, runs = _runtime(runner, crew_flow())
    output = await _execute(client, ctx, RUN)
    assert output.status == "succeeded"
    assert len(runner.calls) == 1
    seg = runner.calls[0]
    assert seg["thread_id"] == "conv-1"
    assert seg["turn_budget"] == 10  # segment_max_turns default
    assert seg["resume_value"] is None
    assert ("run-crew-1", "succeeded") in runs.transitions


async def test_a_turns_answer_is_kept_as_the_runs_output(client: Client) -> None:
    """Chat run grouping: no crew step writes the answer, so without this
    a chat turn ended with no output at all and nothing but its expired stream
    had ever held what the crew said."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "Hi, Ada."}])
    ctx, runs = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-ans"})
    await _execute(client, ctx, run)

    ref = runs.output_refs["run-crew-ans"]
    assert ref == "ws/ws-1/runs/run-crew-ans/steps/crew/output.json"
    assert ctx.object_store is not None
    assert await ctx.object_store.get_json(ref) == {"main": [{"json": {"answer": "Hi, Ada."}}]}


async def test_a_failed_turn_keeps_no_answer(client: Client) -> None:
    class ExplodingRunner:
        async def run_segment(
            self,
            segment: dict[str, Any],
            *,
            heartbeat: Callable[..., None],
            reserve: Callable[[float], Awaitable[bool]] | None = None,
        ) -> dict[str, Any]:
            raise ApplicationError("harness blew up", non_retryable=True)

    ctx, runs = _runtime(ExplodingRunner(), crew_flow())  # type: ignore[arg-type]
    run = RUN.model_copy(update={"run_id": "run-crew-noans"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        with pytest.raises(WorkflowFailureError):
            await client.execute_workflow(
                CrewWorkflow.run, run, id="wf-run-crew-noans", task_queue=TQ_DEFAULT
            )
    assert runs.output_refs["run-crew-noans"] is None


async def test_turn_budget_rolls_into_a_fresh_segment(client: Client) -> None:
    runner = ScriptedRunner(
        [
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "final_answer", "turns_used": 2, "answer": "done"},
        ]
    )
    ctx, _ = _runtime(runner, crew_flow(max_iterations=30))
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-crew-2"}))
    assert output.status == "succeeded"
    budgets = [seg["turn_budget"] for seg in runner.calls]
    # min(segment_max_turns, max_iterations - turns): 10 then min(10, 20).
    assert budgets == [10, 10]


async def test_awaiting_human_resumes_on_signal(client: Client) -> None:
    runner = ScriptedRunner(
        [
            {"kind": "awaiting_human", "turns_used": 2, "prompt": "Which region?"},
            {"kind": "final_answer", "turns_used": 1, "answer": "done"},
        ]
    )
    ctx, _ = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-3"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            CrewWorkflow.run, run, id="wf-run-crew-3", task_queue=TQ_DEFAULT
        )
        # Arrives in the inbox before (or while) the workflow parks — either
        # way wait_condition sees it and resumes with the message content.
        await handle.signal(CrewWorkflow.human_input, HumanMessage(content="eu-west"))
        output = await handle.result()
    assert output.status == "succeeded"
    assert runner.calls[1]["resume_value"] == "eu-west"


async def test_park_timeout_resumes_with_timeout_default(client: Client) -> None:
    runner = ScriptedRunner(
        [
            {"kind": "awaiting_human", "turns_used": 2, "prompt": "Approve?"},
            {"kind": "final_answer", "turns_used": 1, "answer": "done"},
        ]
    )
    ctx, _ = _runtime(
        runner, crew_flow(human_input_timeout_s=60.0, timeout_default="proceed without approval")
    )
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-crew-4"}))
    assert output.status == "succeeded"
    assert runner.calls[1]["resume_value"] == "proceed without approval"


async def test_continue_as_new_at_forty_turns(client: Client) -> None:
    """At 40 turns the workflow Continues-As-New carrying
    (start_turns, resume) — the follow-on run's first segment sees them."""
    runner = ScriptedRunner(
        [
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "turn_budget", "turns_used": 10},  # turns == 40 -> CAN
            {"kind": "final_answer", "turns_used": 1, "answer": "done"},
        ]
    )
    ctx, _ = _runtime(runner, crew_flow(max_iterations=100))
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-crew-5"}))
    assert output.status == "succeeded"
    start_turns = [seg["run"]["start_turns"] for seg in runner.calls]
    assert start_turns == [0, 0, 0, 0, 40]
    # The follow-on run re-enters the loop where the old history left off.
    assert runner.calls[4]["turn_budget"] == 10


def _binary_ref(id_: str) -> dict[str, Any]:
    return {
        "id": id_,
        "file_name": f"{id_}.png",
        "mime_type": "image/png",
        "size_bytes": 8,
        "storage_key": f"ws/ws-1/binary/{id_}",
    }


async def test_binary_refs_accumulate_across_segments_and_can(client: Client) -> None:
    """A tool may emit binary in a segment that then rolls the turn
    budget (and Continues-As-New), not just the final one. The workflow must
    accumulate every segment's refs — across the CAN boundary — so the crew
    node's output item carries the full set. Regression: only the final
    segment's refs used to survive."""
    runner = ScriptedRunner(
        [
            {
                "kind": "turn_budget",
                "turns_used": 10,
                "binary": {"call-1:poster": _binary_ref("a")},
            },
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "turn_budget", "turns_used": 10},  # turns == 40 -> CAN
            {
                "kind": "final_answer",
                "turns_used": 1,
                "answer": "done",
                "binary": {"call-9:chart": _binary_ref("b")},
            },
        ]
    )
    ctx, _ = _runtime(runner, crew_flow(max_iterations=100))
    # Nested crew-as-node (`nested` derives from a non-empty step_prefix):
    # `_finish` returns the accumulated refs on the RunOutput the parent
    # pipeline persists onto the node's output item.
    run = RUN.model_copy(update={"run_id": "run-crew-bin", "step_prefix": "crew1."})
    output = await _execute(client, ctx, run)
    assert output.status == "succeeded"
    assert set(output.binary) == {"call-1:poster", "call-9:chart"}
    assert output.binary["call-1:poster"].storage_key == "ws/ws-1/binary/a"


async def test_delegation_trace_lands_in_run_steps(client: Client) -> None:
    runner = ScriptedRunner(
        [
            {
                "kind": "final_answer",
                "turns_used": 2,
                "answer": "done",
                "steps": [
                    {
                        "run_id": "run-crew-6",
                        "workspace_id": "ws-1",
                        "node_id": "delegate:1:researcher",
                        "node_type": "crew.delegate",
                        "step_index": 1,
                        "status": "succeeded",
                    }
                ],
            }
        ]
    )
    ctx, runs = _runtime(runner, crew_flow())
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-crew-6"}))
    assert output.status == "succeeded"
    assert [step.node_id for step in runs.steps] == ["delegate:1:researcher"]
    assert runs.steps[0].node_type == "crew.delegate"


async def test_parked_workflow_holds_no_activity(client: Client) -> None:
    """Accept line: the human wait lives in the PARKED
    workflow — while awaiting_human, Temporal shows no pending activity
    (no worker slot, no heartbeat, no start_to_close burning)."""
    runner = ScriptedRunner(
        [
            {
                "kind": "awaiting_human",
                "turns_used": 1,
                "prompt": "Approve running deploy?",
                "human_kind": "approval",
                "pending_tool": {"name": "deploy", "args": {"env": "prod"}},
            },
            {"kind": "final_answer", "turns_used": 1, "answer": "done"},
        ]
    )
    ctx, _ = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-park"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            CrewWorkflow.run, run, id="wf-run-crew-park", task_queue=TQ_DEFAULT
        )
        parked = False
        for _ in range(200):
            if len(runner.calls) == 1:
                description = await handle.describe()
                if not description.raw_description.pending_activities:
                    parked = True
                    break
            await asyncio.sleep(0.05)
        assert parked, "workflow never parked without a pending activity"
        description = await handle.describe()
        assert description.status == WorkflowExecutionStatus.RUNNING
        assert not description.raw_description.pending_activities

        # Resume continues at the exact park point with the decision payload.
        await handle.signal(CrewWorkflow.human_input, HumanMessage(decision="approve"))
        output = await handle.result()
    assert output.status == "succeeded"
    assert runner.calls[1]["resume_value"] == {"decision": "approve"}


async def test_approval_timeout_rejects_instead_of_injecting_text(client: Client) -> None:
    """Human_input_timeout policy: an approval gate never
    auto-approves — the park timeout resumes with a reject decision, not
    with timeout_default as if a human had typed it."""
    runner = ScriptedRunner(
        [
            {
                "kind": "awaiting_human",
                "turns_used": 1,
                "prompt": "Approve?",
                "human_kind": "approval",
                "pending_tool": {"name": "deploy", "args": {}},
            },
            {"kind": "final_answer", "turns_used": 1, "answer": "done"},
        ]
    )
    ctx, _ = _runtime(
        runner, crew_flow(human_input_timeout_s=60.0, timeout_default="no reply in time")
    )
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-crew-toa"}))
    assert output.status == "succeeded"
    assert runner.calls[1]["resume_value"] == {
        "decision": "reject",
        "message": "no reply in time",
    }


async def test_edit_decision_carries_the_substituted_args(client: Client) -> None:
    runner = ScriptedRunner(
        [
            {
                "kind": "awaiting_human",
                "turns_used": 1,
                "prompt": "Approve?",
                "human_kind": "approval",
                "pending_tool": {"name": "deploy", "args": {"env": "prod"}},
            },
            {"kind": "final_answer", "turns_used": 1, "answer": "done"},
        ]
    )
    ctx, _ = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-edit"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            CrewWorkflow.run, run, id="wf-run-crew-edit", task_queue=TQ_DEFAULT
        )
        await handle.signal(
            CrewWorkflow.human_input,
            HumanMessage(decision="edit", content="staging first", edited_args={"env": "staging"}),
        )
        await handle.result()
    assert runner.calls[1]["resume_value"] == {
        "decision": "edit",
        "message": "staging first",
        "args": {"env": "staging"},
    }


async def test_finalize_clears_the_conversation_pointer(client: Client) -> None:
    """`finalize_conversation` runs at workflow end and clears
    `current_workflow_id` — keyed to this workflow's own id so the store's
    compare-and-swap can protect a successor's pointer."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, runs = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-fc"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        await client.execute_workflow(
            CrewWorkflow.run, run, id="conv-conv-1-run-crew-fc", task_queue=TQ_DEFAULT
        )
    assert runs.cleared == [("conv-1", "conv-conv-1-run-crew-fc")]


async def test_failed_run_also_clears_the_conversation_pointer(client: Client) -> None:
    class ExplodingRunner:
        async def run_segment(
            self,
            segment: dict[str, Any],
            *,
            heartbeat: Callable[..., None],
            reserve: Callable[[float], Awaitable[bool]] | None = None,
        ) -> dict[str, Any]:
            raise ApplicationError("harness blew up", non_retryable=True)

    ctx, runs = _runtime(ExplodingRunner(), crew_flow())  # type: ignore[arg-type]
    run = RUN.model_copy(update={"run_id": "run-crew-ff"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        with pytest.raises(WorkflowFailureError):
            await client.execute_workflow(
                CrewWorkflow.run, run, id="conv-conv-1-run-crew-ff", task_queue=TQ_DEFAULT
            )
    assert runs.cleared == [("conv-1", "conv-conv-1-run-crew-ff")]
    assert ("run-crew-ff", "failed") in runs.transitions


async def test_a_busy_crew_refuses_the_update_as_busy(client: Client) -> None:
    """Chat midturn message: mid-segment the crew has nowhere to put a
    message, so `send_human_input` is rejected as `CONVERSATION_BUSY` — the
    one answer on which routing queues the message as the next turn."""
    entered, release = asyncio.Event(), asyncio.Event()

    class HoldingRunner(ScriptedRunner):
        async def run_segment(
            self,
            segment: dict[str, Any],
            *,
            heartbeat: Callable[..., None],
            reserve: Callable[[float], Awaitable[bool]] | None = None,
        ) -> dict[str, Any]:
            entered.set()
            while not release.is_set():
                heartbeat()
                await asyncio.sleep(0.02)
            return await super().run_segment(segment, heartbeat=heartbeat)

    runner = HoldingRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, _ = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-busy"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            CrewWorkflow.run, run, id="wf-run-crew-busy", task_queue=TQ_DEFAULT
        )
        await asyncio.wait_for(entered.wait(), timeout=10)
        with pytest.raises(WorkflowUpdateFailedError) as refused:
            await handle.execute_update(
                SEND_HUMAN_INPUT_UPDATE, HumanMessage(content="hi again"), id="msg-busy"
            )
        release.set()
        output = await handle.result()
    assert isinstance(refused.value.cause, ApplicationError)
    assert refused.value.cause.type == CONVERSATION_BUSY
    assert output.status == "succeeded"


async def _await_parked(handle: Any) -> None:
    """Until the crew is in its wait: the park activity completed *and* the
    workflow task that applied it finished. "No activity in flight" alone is
    also true between the segment and the park, when the crew is busy."""
    for _ in range(1500):
        events = [event async for event in handle.fetch_history_events()]
        kinds = [EventType.Name(event.event_type) for event in events]
        scheduled = [
            event.activity_task_scheduled_event_attributes.activity_type.name
            for event in events
            if kinds[events.index(event)] == "EVENT_TYPE_ACTIVITY_TASK_SCHEDULED"
        ]
        last = {kind: at for at, kind in enumerate(kinds)}
        if (
            "park_crew_for_human" in scheduled
            and kinds.count("EVENT_TYPE_ACTIVITY_TASK_COMPLETED") == len(scheduled)
            # The task that applied the park's result has finished; what it
            # recorded after (the wait's timer) comes later in the history.
            and last.get("EVENT_TYPE_WORKFLOW_TASK_COMPLETED", -1)
            > last["EVENT_TYPE_ACTIVITY_TASK_COMPLETED"]
        ):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the crew never parked")


async def test_a_stop_during_a_segment_ends_cancelled_not_failed(client: Client) -> None:
    """A Stop that lands while an activity is in flight reaches the workflow
    as `ActivityError(cause=CancelledError)`. It was finalized `failed`, as an
    internal error; it is a cancel."""
    entered, release = asyncio.Event(), asyncio.Event()

    class HoldingRunner(ScriptedRunner):
        async def run_segment(
            self,
            segment: dict[str, Any],
            *,
            heartbeat: Callable[..., None],
            reserve: Callable[[float], Awaitable[bool]] | None = None,
        ) -> dict[str, Any]:
            entered.set()
            while not release.is_set():
                heartbeat()
                await asyncio.sleep(0.02)
            return await super().run_segment(segment, heartbeat=heartbeat)

    runner = HoldingRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, runs = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-stop"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            CrewWorkflow.run, run, id="conv-conv-1-run-crew-stop", task_queue=TQ_DEFAULT
        )
        await asyncio.wait_for(entered.wait(), timeout=10)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        release.set()
    assert ("run-crew-stop", "cancelled") in runs.transitions
    assert ("run-crew-stop", "failed") not in runs.transitions


async def test_a_parked_crew_accepts_the_update_and_delivers_it(client: Client) -> None:
    """Parked on a question, the crew takes `send_human_input`; the reply
    resumes it, and its update id is the message marked delivered."""
    runner = ScriptedRunner(
        [
            {"kind": "awaiting_human", "turns_used": 1, "prompt": "Which region?"},
            {"kind": "final_answer", "turns_used": 1, "answer": "done"},
        ]
    )
    ctx, runs = _runtime(runner, crew_flow())
    delivered: list[tuple[str, str]] = []

    async def deliver_message(
        workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> bool:
        delivered.append((message_id, run_id))
        return True

    runs.deliver_message = deliver_message  # type: ignore[method-assign]
    run = RUN.model_copy(update={"run_id": "run-crew-upd"})
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            CrewWorkflow.run, run, id="wf-run-crew-upd", task_queue=TQ_DEFAULT
        )
        await _await_parked(handle)
        await handle.execute_update(
            SEND_HUMAN_INPUT_UPDATE, HumanMessage(content="eu-west"), id="msg-7"
        )
        output = await handle.result()
    assert output.status == "succeeded"
    assert runner.calls[1]["resume_value"] == "eu-west"
    assert delivered == [("msg-7", "run-crew-upd")]


async def test_a_turn_whose_message_is_gone_cancels_without_the_model(client: Client) -> None:
    """A queued turn starts, but its message was cancelled, expired or
    answered by another turn meanwhile. It ends `cancelled` before a single
    model call, and the conversation moves on."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, runs = _runtime(runner, crew_flow())

    async def deliver_message(
        workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> bool:
        return False

    runs.deliver_message = deliver_message  # type: ignore[method-assign]
    # Started the earlier way, with the message as its input: the first
    # segment's delivered mark is the check.
    run = RUN.model_copy(
        update={"run_id": "run-crew-sup", "input_message_id": "msg-gone", "resume_value": "hi"}
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        output = await client.execute_workflow(
            CrewWorkflow.run, run, id="conv-conv-1-run-crew-sup", task_queue=TQ_DEFAULT
        )
    assert output.status == "cancelled"
    assert runner.calls == []
    assert runs.cleared == [("conv-1", "conv-conv-1-run-crew-sup")]


async def test_a_turn_started_with_its_message_as_the_update_runs_on_it(client: Client) -> None:
    """(design): routing starts a turn with one Update-with-Start. The
    turn's first message enters through `send_human_input`, like every
    other, and the first segment answers it."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, runs = _runtime(runner, crew_flow())
    delivered: list[str] = []

    async def deliver_message(
        workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> bool:
        delivered.append(message_id)
        return True

    runs.deliver_message = deliver_message  # type: ignore[method-assign]
    run = RUN.model_copy(update={"run_id": "run-crew-uws", "input_message_id": "msg-1"})
    start = WithStartWorkflowOperation(
        CrewWorkflow.run,
        run,
        id="conv-conv-1-run-crew-uws",
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        task_queue=TQ_DEFAULT,
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        await client.start_update_with_start_workflow(
            SEND_HUMAN_INPUT_UPDATE,
            HumanMessage(content="hello"),
            id="msg-1",
            start_workflow_operation=start,
            wait_for_stage=WorkflowUpdateStage.ACCEPTED,
        )
        output = await (await start.workflow_handle()).result()
    assert output.status == "succeeded"
    assert runner.calls[0]["resume_value"] == "hello"
    assert delivered == ["msg-1"]


async def test_a_turn_whose_update_never_lands_reads_its_message_from_postgres(
    client: Client,
) -> None:
    """Postgres is the source of truth. A turn started for a message
    whose Update was lost reads it after the first-input wait."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, runs = _runtime(runner, crew_flow())

    async def take_message(
        workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> HumanMessage:
        assert (conversation_id, message_id, run_id) == ("conv-1", "msg-lost", "run-crew-lost")
        return HumanMessage(content="from postgres")

    runs.take_message = take_message  # type: ignore[method-assign, assignment]
    run = RUN.model_copy(update={"run_id": "run-crew-lost", "input_message_id": "msg-lost"})
    output = await _execute(client, ctx, run)
    assert output.status == "succeeded"
    assert runner.calls[0]["resume_value"] == "from postgres"


async def test_a_turn_whose_lost_message_is_gone_cancels(client: Client) -> None:
    """The same fallback, but the message was cancelled meanwhile — the
    fake store's `take_message` answers None — so there is nothing to answer."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, _ = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-gone", "input_message_id": "msg-gone"})
    output = await _execute(client, ctx, run)
    assert output.status == "cancelled"
    assert runner.calls == []


async def test_extraction_fires_for_end_user_run(client: Client) -> None:
    """A successful chat run with an end user triggers the
    post-conversation memory-extraction activity, carrying the identity."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, _ = _runtime(runner, crew_flow())
    run = RUN.model_copy(update={"run_id": "run-crew-eu", "end_user_id": "eu-42"})
    output = await _execute(client, ctx, run)
    assert output.status == "succeeded"
    assert len(runner.extractions) == 1
    payload = runner.extractions[0]
    assert payload["end_user_id"] == "eu-42"
    assert payload["conversation_id"] == "conv-1"
    assert payload["workspace_id"] == "ws-1"
    # The flow coordinates ride along so the runner can resolve the
    # crew config and apply the authoritative memory_mode gate.
    assert payload["flow_id"] == "flow-crew"
    assert payload["flow_version"] == 1


async def test_no_extraction_without_end_user(client: Client) -> None:
    """No end user identity → no extraction (editor/API runs are not
    per-end-user)."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "done"}])
    ctx, _ = _runtime(runner, crew_flow())
    await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-crew-noeu"}))
    assert runner.extractions == []


async def test_load_crew_reads_root_node_params() -> None:
    runner = ScriptedRunner([])
    ctx, _ = _runtime(
        runner, crew_flow(max_iterations=25, segment_max_turns=5, timeout_default="carry on")
    )
    spec = await CrewActivities(ctx).load_crew(RUN)
    assert (spec.max_iterations, spec.segment_max_turns) == (25, 5)
    assert spec.timeout_default == "carry on"
    assert spec.human_input_timeout_s == 86_400.0  # default kept
    assert spec.member_threads == "per_call"  # default kept


async def test_load_crew_reads_member_threads() -> None:
    ctx, _ = _runtime(ScriptedRunner([]), crew_flow(member_threads="persistent"))
    spec = await CrewActivities(ctx).load_crew(RUN)
    assert spec.member_threads == "persistent"


async def test_privacy_erase_workflow_erases_the_threads(client: Client) -> None:
    """`PrivacyEraseWorkflow` hands the subject's conversation ids to
    the `SegmentRunner.erase_threads` seam via the `erase_threads` activity."""
    runner = ScriptedRunner([])
    ctx, _ = _runtime(runner, crew_flow())
    async with create_worker(client, ctx, TQ_DEFAULT):
        await client.execute_workflow(
            PrivacyEraseWorkflow.run,
            PrivacyEraseInput(workspace_id="ws-1", conversation_ids=["conv-a", "conv-b"]),
            id="wf-privacy-erase-1",
            task_queue=TQ_DEFAULT,
        )
    assert runner.erased == [("ws-1", ["conv-a", "conv-b"])]


async def test_privacy_erase_workflow_noop_without_conversations(client: Client) -> None:
    """A subject with no conversations dispatches no activity at all."""
    runner = ScriptedRunner([])
    ctx, _ = _runtime(runner, crew_flow())
    async with create_worker(client, ctx, TQ_DEFAULT):
        await client.execute_workflow(
            PrivacyEraseWorkflow.run,
            PrivacyEraseInput(workspace_id="ws-1", conversation_ids=[]),
            id="wf-privacy-erase-empty",
            task_queue=TQ_DEFAULT,
        )
    assert runner.erased == []


def test_heavy_limiter_fails_fast_over_cap() -> None:
    limiter = WorkspaceHeavyLimiter(cap=2)
    limiter.acquire("ws-a")
    limiter.acquire("ws-a")
    with pytest.raises(ApplicationError) as excinfo:
        limiter.acquire("ws-a")
    assert excinfo.value.type == "WorkspaceBusyError"
    limiter.acquire("ws-b")  # other workspaces unaffected
    limiter.release("ws-a")
    limiter.acquire("ws-a")  # slot freed


# -- The per-run cost cap -------------------------------------------------


def _usage_step(run_id: str, node_id: str, cost: str) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "workspace_id": "ws-1",
        "node_id": node_id,
        "node_type": "crew.usage",
        "step_index": 0,
        "status": "succeeded",
        "cost_usd": cost,
    }


async def test_cost_cap_stops_the_run_between_segments(client: Client) -> None:
    """The first segment spends past the cap; the second never starts, and the
    run fails with the author's limit named — classified, not retried."""
    run = RUN.model_copy(update={"run_id": "run-cap-1"})
    runner = ScriptedRunner(
        [
            {
                "kind": "turn_budget",
                "turns_used": 10,
                "steps": [_usage_step("run-cap-1", "crew-usage:0", "0.60")],
            },
            {"kind": "final_answer", "turns_used": 1, "answer": "unreachable"},
        ]
    )
    ctx, runs = _runtime(runner, crew_flow(max_cost_usd=0.5))
    output = await _execute(client, ctx, run)

    assert output.status == "failed"
    assert output.run_error is not None and output.run_error.code == "workflow.cost_limit"
    assert output.error == "Stopped at the $0.50 cost limit for one run."
    assert len(runner.calls) == 1
    assert runner.calls[0]["cost_budget_usd"] == 0.5  # nothing spent yet
    assert ("run-cap-1", "failed") in runs.transitions
    assert [step.node_id for step in runs.steps] == ["crew-usage:0"]  # spend kept


async def test_cost_cap_mid_segment_fails_the_run(client: Client) -> None:
    """The harness stopped the segment at a superstep (`cost_cap`)."""
    runner = ScriptedRunner(
        [
            {
                "kind": "cost_cap",
                "turns_used": 1,
                "answer": "partial",
                "steps": [_usage_step("run-cap-2", "crew-usage:0", "0.51")],
            }
        ]
    )
    ctx, _ = _runtime(runner, crew_flow(max_cost_usd=0.5))
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-cap-2"}))
    assert output.status == "failed"
    assert output.run_error is not None and output.run_error.code == "workflow.cost_limit"


async def test_cost_cap_counts_what_a_pipeline_tool_already_spent(client: Client) -> None:
    """A pipeline-as-tool child writes its rows under the crew's prefix on the
    same run; spend already over the cap stops the next segment from starting."""
    runner = ScriptedRunner([{"kind": "final_answer", "turns_used": 1, "answer": "x"}])
    ctx, runs = _runtime(runner, crew_flow(max_cost_usd=0.5))
    await runs.record_step(
        StepRecord.model_validate(_usage_step("run-cap-3", "pipe2.enrich", "0.70"))
    )
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-cap-3"}))
    assert output.status == "failed"
    assert runner.calls == []


async def test_cost_cap_is_reported_upward_by_a_nested_crew(client: Client) -> None:
    """A Crew step's own cap wins over the crew's, counts only that step's
    rows, and comes back as a failed outcome for the parent's on_error."""
    run = RUN.model_copy(update={"run_id": "run-cap-4", "step_prefix": "ask.", "max_cost_usd": 0.2})
    runner = ScriptedRunner(
        [
            {
                "kind": "turn_budget",
                "turns_used": 10,
                "steps": [_usage_step("run-cap-4", "crew-usage:0", "0.25")],
            }
        ]
    )
    ctx, runs = _runtime(runner, crew_flow(max_cost_usd=5))
    # The parent pipeline's own spend is not the crew step's.
    await runs.record_step(StepRecord.model_validate(_usage_step("run-cap-4", "summarise", "9")))
    output = await _execute(client, ctx, run)

    assert output.status == "failed"
    assert output.run_error is not None and output.run_error.code == "workflow.cost_limit"
    assert output.error == "Stopped at the $0.20 cost limit for one run."
    assert runner.calls[0]["cost_budget_usd"] == 0.2
    assert ("run-cap-4", "failed") not in runs.transitions  # the parent owns the row


async def test_load_crew_lets_a_crew_step_cap_win() -> None:
    ctx, _ = _runtime(ScriptedRunner([]), crew_flow(max_cost_usd=5))
    assert (await CrewActivities(ctx).load_crew(RUN)).max_cost_usd == 5
    stepped = RUN.model_copy(update={"max_cost_usd": 0.25})
    assert (await CrewActivities(ctx).load_crew(stepped)).max_cost_usd == 0.25
    ctx, _ = _runtime(ScriptedRunner([]), crew_flow())
    assert (await CrewActivities(ctx).load_crew(RUN)).max_cost_usd is None


async def test_load_crew_refuses_a_cap_that_is_not_positive() -> None:
    ctx, _ = _runtime(ScriptedRunner([]), crew_flow(max_cost_usd=0))
    with pytest.raises(ApplicationError):
        await CrewActivities(ctx).load_crew(RUN)


async def test_running_out_of_turns_fails_by_default(client: Client) -> None:
    """Crew lead panel: every turn used and no answer is a failure the author
    can read, not a success with nothing in it."""
    runner = ScriptedRunner([{"kind": "turn_budget", "turns_used": 10, "answer": "still going"}])
    ctx, runs = _runtime(runner, crew_flow(max_iterations=10))
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-turns-1"}))

    assert output.status == "failed"
    assert output.run_error is not None and output.run_error.code == "workflow.turn_limit"
    assert output.error == "Stopped at the 10-turn limit for one run before the crew answered."
    assert ("run-turns-1", "failed") in runs.transitions


async def test_running_out_of_turns_can_return_what_the_lead_last_said(client: Client) -> None:
    runner = ScriptedRunner(
        [
            {"kind": "turn_budget", "turns_used": 5, "answer": "first draft"},
            {"kind": "turn_budget", "turns_used": 5, "answer": "second draft"},
        ]
    )
    ctx, _ = _runtime(runner, crew_flow(max_iterations=10, on_max_iterations="return_last"))
    run = RUN.model_copy(update={"run_id": "run-turns-2", "step_prefix": "crew1."})
    output = await _execute(client, ctx, run)

    assert output.status == "succeeded"
    assert output.answer == "second draft"


async def test_a_spent_run_is_not_rolled_over(client: Client) -> None:
    """At the default 40 turns the old loop continued-as-new into a run with
    no turns left, which then ended at once without the lead's last words."""
    runner = ScriptedRunner(
        [
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "turn_budget", "turns_used": 10},
            {"kind": "turn_budget", "turns_used": 10, "answer": "last words"},
        ]
    )
    ctx, _ = _runtime(runner, crew_flow(on_max_iterations="return_last"))
    run = RUN.model_copy(update={"run_id": "run-turns-3", "step_prefix": "crew1."})
    output = await _execute(client, ctx, run)

    assert output.status == "succeeded"
    assert output.answer == "last words"
    assert [seg["run"]["start_turns"] for seg in runner.calls] == [0, 0, 0, 0]


async def test_an_unanswered_question_can_fail_the_run(client: Client) -> None:
    runner = ScriptedRunner(
        [
            {"kind": "awaiting_human", "turns_used": 1, "prompt": "Which region?"},
            {"kind": "final_answer", "turns_used": 1, "answer": "unreachable"},
        ]
    )
    ctx, _ = _runtime(runner, crew_flow(human_input_timeout_s=60.0, on_human_timeout="fail"))
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-wait-1"}))

    assert output.status == "failed"
    assert output.run_error is not None and output.run_error.code == "workflow.human_timeout"
    assert len(runner.calls) == 1


async def test_an_unanswered_approval_is_still_rejected_when_questions_fail(
    client: Client,
) -> None:
    """An approval that times out is rejected, whatever the policy for
    questions — the lead hears why and carries on."""
    runner = ScriptedRunner(
        [
            {
                "kind": "awaiting_human",
                "turns_used": 1,
                "prompt": "Approve?",
                "human_kind": "approval",
                "pending_tool": {"name": "deploy", "args": {}},
            },
            {"kind": "final_answer", "turns_used": 1, "answer": "done"},
        ]
    )
    ctx, _ = _runtime(
        runner,
        crew_flow(
            human_input_timeout_s=60.0, timeout_default="not approved", on_human_timeout="fail"
        ),
    )
    output = await _execute(client, ctx, RUN.model_copy(update={"run_id": "run-wait-2"}))

    assert output.status == "succeeded"
    assert runner.calls[1]["resume_value"] == {"decision": "reject", "message": "not approved"}


@pytest.mark.parametrize(
    "params",
    [
        {"max_iterations": 0},
        {"segment_max_turns": 0},
        {"human_input_timeout_s": 0},
        {"on_max_iterations": "shrug"},
    ],
)
async def test_load_crew_refuses_limits_that_cannot_work(params: dict[str, Any]) -> None:
    ctx, _ = _runtime(ScriptedRunner([]), crew_flow(**params))
    with pytest.raises(ApplicationError):
        await CrewActivities(ctx).load_crew(RUN)


def test_a_crew_step_cost_limit_must_be_a_positive_amount() -> None:
    from tamtree_engine.activities.pipeline.plan import _optional_usd
    from tamtree_kernel.errors import TamtreeRunError

    assert _optional_usd(None) is None and _optional_usd("") is None
    assert _optional_usd("2.5") == 2.5
    for bad in (0, -1, "lots"):
        with pytest.raises(TamtreeRunError):
            _optional_usd(bad)

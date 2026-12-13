"""Crew step mode: a lead's delegation parks as a `delegate` call, and the
workflow runs the member as a `CrewMemberWorkflow` child, stepping on its own
thread, until it answers. The lead resumes once with every member's reply.

The harness is faked behind `SegmentRunner`: the lead's steps and each
member's steps (told apart by the segment's `member`) play back their own
scripts. What is exercised is the engine's half: the children, their bound
(`max_parallel_members`), a member's own parked tools, for a member that
failed for good, a big reply by ref, and replay."""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from typing import Any

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    TQ_TOOL,
    CrewMemberWorkflow,
    CrewRunInput,
    CrewWorkflow,
    EngineSettings,
    HumanMessage,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    RunOutput,
    RuntimeContext,
)
from tamtree_engine.activities.crew import TOOL_RESULT_INLINE_BYTES
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.errors import TamtreeRunError
from tamtree_plugin_sdk import ToolLimits, ToolResult, ToolSpec
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner

from .test_crew_workflow import AgentRootNode, SpyRunStore, crew_flow

Step = dict[str, Any] | BaseException


class CrewRunner:
    """SegmentRunner double: the lead's steps from `lead`, each member's from
    `members[call_id]`. A script entry that is an exception is raised, and an
    entry stays put while `sticky` names its delegation (it fails every
    attempt). Every segment input is recorded."""

    def __init__(
        self,
        lead: list[Step],
        members: dict[str, list[Step]] | None = None,
        *,
        sticky: frozenset[str] = frozenset(),
    ) -> None:
        self.lead = list(lead)
        self.members = {call: list(steps) for call, steps in (members or {}).items()}
        self.sticky = sticky
        self.calls: list[dict[str, Any]] = []
        self.estimate = 0.25  # What each step asks to hold

    def lead_calls(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call.get("member") is None]

    def member_calls(self, call_id: str) -> list[dict[str, Any]]:
        return [
            call
            for call in self.calls
            if call.get("member") is not None and call["member"]["call_id"] == call_id
        ]

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[[], None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        heartbeat()
        self.calls.append(segment)
        if reserve is not None and not await reserve(self.estimate):
            # The harness makes no call and ends the step at the cap.
            return {"kind": "cost_cap", "turns_used": 0}
        member = segment.get("member")
        script = self.lead if member is None else self.members[member["call_id"]]
        if not script:
            raise AssertionError("segment script exhausted")
        step = script[0] if member is not None and member["call_id"] in self.sticky else None
        step = step if step is not None else script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return dict(step)

    async def extract_memory(self, payload: dict[str, Any]) -> None:
        return None

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        return None


class SlowTools:
    """A tool runtime whose every call takes a moment, counting how many run
    at once: each member's first step parks one, so this is how many members
    ran at once, measured where the heavy limiter cannot hide it."""

    name = "slow"

    def __init__(self) -> None:
        self.running = 0
        self.most = 0
        self.keys: list[str | None] = []

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: Any = None,
    ) -> ToolResult:
        self.keys.append(idempotency_key)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(0.2)
        finally:
            self.running -= 1
        return ToolResult(ok=True, output={"q": input.get("q")}, error=None, duration_ms=200)


def _delegate(call_id: str, member: str = "researcher") -> dict[str, Any]:
    return {
        "id": f"int-{call_id}",
        "kind": "delegate",
        "delegate": {"member": member, "brief": f"Do {call_id}.", "call_id": call_id},
    }


def _tool(call_id: str) -> dict[str, Any]:
    return {
        "id": f"int-tool-{call_id}",
        "kind": "tool",
        "tool": {
            "call_id": f"tool-{call_id}",
            "spec": ToolSpec(id="lookup", kind="native").model_dump(mode="json"),
            "input": {"q": call_id},
            "idempotency_key": f"run:m:1:{call_id}:1:tool-{call_id}",
            "limits": ToolLimits(timeout_s=5).model_dump(mode="json"),
        },
    }


def _parked(*calls: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "tool_calls", "turns_used": 1, "tool_calls": list(calls)}


def _answer(text: str, **extra: Any) -> dict[str, Any]:
    return {"kind": "final_answer", "turns_used": 1, "answer": text, **extra}


_FINAL = _answer("done")


@pytest.fixture(scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


def _ctx(
    runner: CrewRunner,
    tools: Any = None,
    *,
    parallel: int = 4,
    flow: FlowDefinition | None = None,
    runs: SpyRunStore | None = None,
) -> RuntimeContext:
    registry = PluginRegistry()
    root = AgentRootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    return RuntimeContext(
        registry=registry,
        settings=EngineSettings(ws_max_concurrent_heavy=parallel),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({("flow-crew", 1): flow or crew_flow()}),
        runs=runs or SpyRunStore(),
        crew=runner,
        tool_runtime=tools,
    )


def _run(run_id: str) -> CrewRunInput:
    return CrewRunInput(
        run_id=run_id,
        flow_id="flow-crew",
        flow_version=1,
        workspace_id="ws-1",
        conversation_id=f"conv-{run_id}",
        input_message_id=None,
    )


async def _start(client: Client, ctx: RuntimeContext, run_id: str) -> Any:
    """Run the crew to its end on both queues; the handle, for its history."""
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(create_worker(client, ctx, TQ_DEFAULT))
        await stack.enter_async_context(create_worker(client, ctx, TQ_TOOL))
        handle = await client.start_workflow(
            CrewWorkflow.run, _run(run_id), id=f"wf-{run_id}", task_queue=TQ_DEFAULT
        )
        await handle.result()
        return handle


async def _execute(client: Client, ctx: RuntimeContext, run_id: str) -> RunOutput:
    handle = await _start(client, ctx, run_id)
    output: RunOutput = await handle.result()
    return output


async def test_two_delegations_run_as_children_and_resume_the_lead_together(
    env: WorkflowEnvironment,
) -> None:
    """The headline: two `delegate` calls in one lead step start two
    children. One answers at once; the other parks a tool, which runs as its
    own `run_tool` activity, and then answers. The lead resumes once with
    both replies, keyed by interrupt id."""
    runner = CrewRunner(
        [_parked(_delegate("call-a"), _delegate("call-b")), _FINAL],
        {
            "call-a": [_answer("A found it.")],
            "call-b": [_parked(_tool("call-b")), _answer("B found it.", read_untrusted=True)],
        },
    )
    tools = SlowTools()
    output = await _execute(env.client, _ctx(runner, tools), "run-members")

    assert output.status == "succeeded"
    resumed = runner.lead_calls()[1]["resume_value"]
    assert resumed == {
        "int-call-a": {"ok": True, "read_untrusted": False, "reply": "A found it."},
        "int-call-b": {"ok": True, "read_untrusted": True, "reply": "B found it."},
    }
    first, second = runner.member_calls("call-b")
    # Its own thread, under the conversation's; the lead's turn names it.
    assert first["thread_id"] == "conv-run-members/m/run-members/1/call-b"
    assert first["member"] == {
        "name": "researcher",
        "call_id": "call-b",
        "brief": "Do call-b.",
        "lead_turn": 1,
        "events_shown": 0,
        "events_hidden": 0,
        "last_step": False,  # 12 steps by default, this is the first
    }
    assert first["turn_budget"] == 1
    assert first["run"]["input_message_id"] is None
    assert first["run"]["start_turns"] == 0
    # The member's tool ran as an activity, and its result resumed it.
    assert tools.keys == ["run:m:1:call-b:1:tool-call-b"]
    assert second["resume_value"] == {
        "int-tool-call-b": {
            "ok": True,
            "output": {"q": "call-b"},
            "error": None,
            "deduplicated": False,
            "binary": {},
        }
    }
    assert second["segment_seq"] == 1


async def test_a_member_s_event_cap_is_carried_from_step_to_step(
    env: WorkflowEnvironment,
) -> None:
    runner = CrewRunner(
        [_parked(_delegate("call-a")), _FINAL],
        {
            "call-a": [
                {**_parked(_tool("call-a")), "member_events": {"shown": 60, "hidden": 3}},
                _answer("A."),
            ]
        },
    )
    await _execute(env.client, _ctx(runner, SlowTools()), "run-member-cap")
    _, second = runner.member_calls("call-a")
    assert (second["member"]["events_shown"], second["member"]["events_hidden"]) == (60, 3)


async def test_six_delegations_never_run_more_than_the_bound_at_once(
    env: WorkflowEnvironment,
) -> None:
    """`max_parallel_members` (the workspace's heavy cap) bounds the
    children of one step; the rest wait in the workflow."""
    calls = [f"call-{n}" for n in range(6)]
    runner = CrewRunner(
        [_parked(*(_delegate(call) for call in calls)), _FINAL],
        {call: [_parked(_tool(call)), _answer(f"{call} done.")] for call in calls},
    )
    tools = SlowTools()
    output = await _execute(env.client, _ctx(runner, tools, parallel=2), "run-member-fan")

    assert output.status == "succeeded"
    assert len(tools.keys) == 6
    assert tools.most == 2
    assert set(runner.lead_calls()[1]["resume_value"]) == {f"int-{call}" for call in calls}


async def test_a_member_that_fails_for_good_is_a_result_for_the_lead(
    env: WorkflowEnvironment,
) -> None:
    """In step mode: a member whose every step attempt fails transiently
    fails its child; the lead reads why, and its sibling's reply is kept."""
    runner = CrewRunner(
        [_parked(_delegate("call-a"), _delegate("call-b", "writer")), _FINAL],
        {"call-a": [_answer("A.")], "call-b": [ConnectionError("worker went away")]},
        sticky=frozenset({"call-b"}),
    )
    output = await _execute(env.client, _ctx(runner), "run-member-dies")

    assert output.status == "succeeded"
    assert len(runner.member_calls("call-b")) == 3  # every attempt of its step
    resumed = runner.lead_calls()[1]["resume_value"]
    assert resumed["int-call-a"]["reply"] == "A."
    failed = resumed["int-call-b"]
    assert failed["ok"] is False
    assert failed["error"].startswith("writer failed: ")
    assert failed["error"].endswith("No result came back.")


async def test_a_member_s_config_fault_still_fails_the_turn(env: WorkflowEnvironment) -> None:
    fault = TamtreeRunError.of("workflow.invalid_definition", "The member is set up wrong.")
    runner = CrewRunner([_parked(_delegate("call-a")), _FINAL], {"call-a": [fault]})
    output = await _execute(env.client, _ctx(runner), "run-member-config")
    assert output.status == "failed"
    assert output.error is not None and "set up wrong" in output.error
    assert len(runner.lead_calls()) == 1  # never resumed


async def test_a_member_s_big_reply_travels_as_a_ref(env: WorkflowEnvironment) -> None:
    big = "x" * (TOOL_RESULT_INLINE_BYTES + 1)
    runner = CrewRunner([_parked(_delegate("call-a")), _FINAL], {"call-a": [_answer(big)]})
    ctx = _ctx(runner)
    await _execute(env.client, ctx, "run-member-big")

    answer = runner.lead_calls()[1]["resume_value"]["int-call-a"]
    assert set(answer) == {"ok", "read_untrusted", "reply_ref"}
    assert ctx.object_store is not None
    assert await ctx.object_store.get_json(answer["reply_ref"]) == {"reply": big}


async def test_a_member_s_question_is_asked_and_its_reply_resumes_it(
    env: WorkflowEnvironment,
) -> None:
    """S4b-3: a member that asks ends its child with the question. The run
    asks in the conversation, as for the lead's own question, and the
    member's next child resumes its thread with the reply, its step count
    going on from where it stopped."""
    ask = {"kind": "awaiting_human", "turns_used": 1, "prompt": "Which region?"}
    runner = CrewRunner(
        [_parked(_delegate("call-a")), _FINAL], {"call-a": [ask, _answer("EU it is.")]}
    )
    ctx = _ctx(runner)
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(create_worker(env.client, ctx, TQ_DEFAULT))
        handle = await env.client.start_workflow(
            CrewWorkflow.run,
            _run("run-member-asks"),
            id="wf-run-member-asks",
            task_queue=TQ_DEFAULT,
        )
        # The reply waits in the inbox until the member's question is asked.
        await handle.signal(CrewWorkflow.human_input, HumanMessage(content="eu-west"))
        output: RunOutput = await handle.result()

    assert output.status == "succeeded"
    first, second = runner.member_calls("call-a")
    assert second["resume_value"] == "eu-west"
    assert second["thread_id"] == first["thread_id"]
    assert second["segment_seq"] == 1
    assert runner.lead_calls()[1]["resume_value"]["int-call-a"]["reply"] == "EU it is."
    generation = env.client.get_workflow_handle("wf-run-member-asks:m:1:call-a:1")
    assert (await generation.describe()).status == WorkflowExecutionStatus.COMPLETED


async def test_a_member_s_unanswered_approval_is_rejected(env: WorkflowEnvironment) -> None:
    """For a member too: an approval that times out is rejected, never
    approved."""
    gate = {
        "kind": "awaiting_human",
        "turns_used": 1,
        "prompt": "Approve?",
        "human_kind": "approval",
        "pending_tool": {"name": "deploy", "args": {}},
    }
    runner = CrewRunner(
        [_parked(_delegate("call-a")), _FINAL], {"call-a": [gate, _answer("Not deployed.")]}
    )
    flow = crew_flow(human_input_timeout_s=60.0, timeout_default="no reply in time")
    output = await _execute(env.client, _ctx(runner, flow=flow), "run-member-gate")
    assert output.status == "succeeded"
    _, second = runner.member_calls("call-a")
    assert second["resume_value"] == {"decision": "reject", "message": "no reply in time"}


async def test_a_stop_cancels_the_running_members(env: WorkflowEnvironment) -> None:
    """A Stop cancels the run, and with it every member child still running."""
    entered, release = asyncio.Event(), asyncio.Event()

    class HoldingRunner(CrewRunner):
        async def run_segment(
            self,
            segment: dict[str, Any],
            *,
            heartbeat: Callable[[], None],
            reserve: Callable[[float], Awaitable[bool]] | None = None,
        ) -> dict[str, Any]:
            if segment.get("member") is not None:
                entered.set()
                while not release.is_set():
                    heartbeat()
                    await asyncio.sleep(0.02)
            return await super().run_segment(segment, heartbeat=heartbeat, reserve=reserve)

    runner = HoldingRunner([_parked(_delegate("call-a")), _FINAL], {"call-a": [_answer("A.")]})
    runs = SpyRunStore()
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            create_worker(env.client, _ctx(runner, runs=runs), TQ_DEFAULT)
        )
        handle = await env.client.start_workflow(
            CrewWorkflow.run,
            _run("run-member-stop"),
            id="wf-run-member-stop",
            task_queue=TQ_DEFAULT,
        )
        await asyncio.wait_for(entered.wait(), timeout=10)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        child = env.client.get_workflow_handle("wf-run-member-stop:m:1:call-a")
        for _ in range(250):
            if (await child.describe()).status != WorkflowExecutionStatus.RUNNING:
                break
            await asyncio.sleep(0.02)
        release.set()
        assert (await child.describe()).status == WorkflowExecutionStatus.CANCELED
    assert ("run-member-stop", "cancelled") in runs.transitions


async def test_a_member_that_hits_the_workspace_budget_ends_the_run(
    env: WorkflowEnvironment,
) -> None:
    """In a member's child: the budget is spent after its step, so the
    run is cancelled at that boundary, as it would be after the lead's."""

    class SpentAfterLead(SpyRunStore):
        def __init__(self) -> None:
            super().__init__()
            self.checks = 0

        async def budget_exceeded(self, workspace_id: str) -> bool:
            self.checks += 1
            return self.checks > 1  # the lead's first step is fine

    runner = CrewRunner([_parked(_delegate("call-a")), _FINAL], {"call-a": [_answer("A.")]})
    runs = SpentAfterLead()
    output = await _execute(env.client, _ctx(runner, runs=runs), "run-member-budget")
    assert output.status == "cancelled"
    assert output.error == "budget_exceeded"
    assert len(runner.lead_calls()) == 1  # never resumed


async def test_a_run_with_member_children_replays(env: WorkflowEnvironment) -> None:
    runner = CrewRunner(
        [_parked(_delegate("call-a"), _delegate("call-b")), _FINAL],
        {"call-a": [_answer("A.")], "call-b": [_parked(_tool("call-b")), _answer("B.")]},
    )
    handle = await _start(env.client, _ctx(runner, SlowTools()), "run-member-replay")
    replayer = Replayer(
        workflows=[CrewWorkflow, CrewMemberWorkflow],
        data_converter=pydantic_data_converter,
        workflow_runner=UnsandboxedWorkflowRunner(),
    )
    await replayer.replay_workflow(await handle.fetch_history())
    child = env.client.get_workflow_handle("wf-run-member-replay:m:1:call-b")
    await replayer.replay_workflow(await child.fetch_history())


# -- Cost reservations ---------------------------------------------------


class ReservingRuns(SpyRunStore):
    """A run store that holds reservations in memory, as the Postgres one does
    under its row lock: spend plus every live hold must fit under the cap."""

    def __init__(self) -> None:
        super().__init__()
        self.held: dict[str, float] = {}
        self.asked: list[tuple[str, float, float]] = []
        self.released: list[str | None] = []
        self.granted: list[str] = []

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
        self.asked.append((key, amount_usd, cap_usd))
        others = sum(amount for held, amount in self.held.items() if held != key)
        if others + amount_usd > cap_usd:
            return False
        self.held[key] = amount_usd
        self.granted.append(key)
        return True

    async def release_cost(self, workspace_id: str, run_id: str, key: str | None = None) -> None:
        self.released.append(key)
        if key is None:
            self.held.clear()
        else:
            self.held.pop(key, None)


async def test_each_step_holds_its_estimate_and_drops_it_once_recorded(
    env: WorkflowEnvironment,
) -> None:
    """Under a cap, every step (the lead's and a member's) holds its
    estimate under its own usage key, and drops it after its spend is
    recorded. With nothing left held, the run ends with no reservation."""
    runner = CrewRunner([_parked(_delegate("call-a")), _FINAL], {"call-a": [_answer("A.")]})
    runs = ReservingRuns()
    flow = crew_flow(max_cost_usd=5.0)
    output = await _execute(env.client, _ctx(runner, flow=flow, runs=runs), "run-member-hold")

    assert output.status == "succeeded"
    assert [key for key, _, _ in runs.asked] == [
        "crew-usage:0",
        "crew-usage:m:1:call-a:0",
        "crew-usage:1",
    ]
    assert {cap for _, _, cap in runs.asked} == {5.0}
    assert runs.released == ["crew-usage:0", "crew-usage:m:1:call-a:0", "crew-usage:1"]
    assert runs.held == {}


async def test_members_that_cannot_all_fit_under_the_cap_stop_the_run(
    env: WorkflowEnvironment,
) -> None:
    """The point: six members ask at once for holds the cap fits two
    of. The rest make no call, and the run stops at the cost limit instead
    of spending six calls past it."""
    calls = [f"call-{n}" for n in range(6)]

    class SlowStepRunner(CrewRunner):
        async def run_segment(
            self,
            segment: dict[str, Any],
            *,
            heartbeat: Callable[[], None],
            reserve: Callable[[float], Awaitable[bool]] | None = None,
        ) -> dict[str, Any]:
            result = await super().run_segment(segment, heartbeat=heartbeat, reserve=reserve)
            if segment.get("member") is not None and result["kind"] != "cost_cap":
                await asyncio.sleep(0.3)  # keep the hold while the others ask
            return result

    runner = SlowStepRunner(
        [_parked(*(_delegate(call) for call in calls)), _FINAL],
        {call: [_answer(f"{call} done.")] for call in calls},
    )
    runner.estimate = 0.4
    runs = ReservingRuns()
    flow = crew_flow(max_cost_usd=1.0)
    output = await _execute(
        env.client, _ctx(runner, flow=flow, runs=runs, parallel=6), "run-member-capped"
    )
    member_asks = [key for key, _, _ in runs.asked if ":m:" in key]
    member_grants = [key for key in runs.granted if ":m:" in key]
    assert len(member_asks) == 6
    # The lead's hold is dropped before its members ask; 0.4 twice fits 1.0.
    assert len(member_grants) == 2
    assert runs.held == {}  # every hold dropped once its step was recorded
    assert output.status == "failed"
    assert output.error is not None and "cost limit" in output.error


async def test_a_step_is_held_for_what_its_agent_already_wrote(
    env: WorkflowEnvironment,
) -> None:
    """Crew economy, criterion 4's engine half: under a cap, the activity
    reads the most each agent wrote in one step of the run and hands the step
    1.25x that as its output allowance — per agent, the lead apart from a
    member. With no record (an agent's first step) it sets none."""

    class WroteBefore(ReservingRuns):
        async def largest_output_tokens(
            self, workspace_id: str, run_id: str, *, member: str | None
        ) -> int:
            return {None: 0, "researcher": 20_000}.get(member, 0)

    runner = CrewRunner([_parked(_delegate("call-a")), _FINAL], {"call-a": [_answer("A.")]})
    flow = crew_flow(max_cost_usd=100.0)
    await _execute(env.client, _ctx(runner, flow=flow, runs=WroteBefore()), "run-allowance")

    assert [call.get("output_allowance") for call in runner.lead_calls()] == [None, None]
    assert [call.get("output_allowance") for call in runner.member_calls("call-a")] == [25_000]

    # No cap, no reservation: the activity does not read it at all.
    runner = CrewRunner([_parked(_delegate("call-b")), _FINAL], {"call-b": [_answer("B.")]})
    await _execute(env.client, _ctx(runner, runs=WroteBefore()), "run-no-cap")
    assert runner.member_calls("call-b")[0].get("output_allowance") is None


class ToolsUntilTheLastStep(CrewRunner):
    """A member that would call tools forever: it answers only on a step the
    workflow marks as its last (crew economy)."""

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[[], None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        member = segment.get("member")
        if member is None:
            return await super().run_segment(segment, heartbeat=heartbeat, reserve=reserve)
        self.calls.append(segment)
        if member.get("last_step"):
            return _answer("Here is what I found before the limit.")
        n = len(self.member_calls(member["call_id"]))
        return _parked(_tool(f"{member['call_id']}-{n}"))


async def test_a_member_answers_on_its_last_step_instead_of_losing_its_work(
    env: WorkflowEnvironment,
) -> None:
    """A delegation has 12 steps by default and its 12th is marked
    last; the lead receives that answer as a normal reply."""
    runner = ToolsUntilTheLastStep([_parked(_delegate("call-a")), _FINAL])
    output = await _execute(env.client, _ctx(runner, SlowTools()), "run-member-last")

    assert output.status == "succeeded"
    steps = runner.member_calls("call-a")
    assert len(steps) == 12
    assert [s["member"]["last_step"] for s in steps] == [False] * 11 + [True]
    reply = runner.lead_calls()[1]["resume_value"]["int-call-a"]
    assert reply["ok"] is True
    assert reply["reply"] == "Here is what I found before the limit."


async def test_a_crew_with_fewer_iterations_keeps_its_lower_member_limit(
    env: WorkflowEnvironment,
) -> None:
    runner = ToolsUntilTheLastStep([_parked(_delegate("call-a")), _FINAL])
    flow = crew_flow(max_iterations=5)
    await _execute(env.client, _ctx(runner, SlowTools(), flow=flow), "run-member-five")
    assert len(runner.member_calls("call-a")) == 5


async def test_a_member_resumed_after_a_person_counts_its_steps_from_where_it_stopped(
    env: WorkflowEnvironment,
) -> None:
    """S4b-3 with: the member asks on its third step; its next generation
    goes on from there, so its last step is still its 12th in all."""

    class AsksThenWorks(ToolsUntilTheLastStep):
        async def run_segment(
            self,
            segment: dict[str, Any],
            *,
            heartbeat: Callable[[], None],
            reserve: Callable[[float], Awaitable[bool]] | None = None,
        ) -> dict[str, Any]:
            member = segment.get("member")
            if member is not None and len(self.member_calls(member["call_id"])) == 2:
                self.calls.append(segment)
                return {"kind": "awaiting_human", "turns_used": 1, "prompt": "Which region?"}
            return await super().run_segment(segment, heartbeat=heartbeat, reserve=reserve)

    runner = AsksThenWorks([_parked(_delegate("call-a")), _FINAL])
    ctx = _ctx(runner, SlowTools())
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(create_worker(env.client, ctx, TQ_DEFAULT))
        await stack.enter_async_context(create_worker(env.client, ctx, TQ_TOOL))
        handle = await env.client.start_workflow(
            CrewWorkflow.run,
            _run("run-member-asks-last"),
            id="wf-run-member-asks-last",
            task_queue=TQ_DEFAULT,
        )
        await handle.signal(CrewWorkflow.human_input, HumanMessage(content="eu-west"))
        output: RunOutput = await handle.result()

    assert output.status == "succeeded"
    steps = runner.member_calls("call-a")
    assert len(steps) == 12
    assert [s["segment_seq"] for s in steps] == list(range(12))
    assert steps[-1]["member"]["last_step"] is True
    assert not any(s["member"]["last_step"] for s in steps[:-1])


class _DyingStepRunner(CrewRunner):
    """`CrewRunner`, except that member `call_id`'s step `step` hangs on its
    first attempt without another heartbeat, as one does whose worker was
    killed mid-call: Temporal times it out and runs the step again."""

    def __init__(self, *args: Any, call_id: str, step: int, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.dying = (call_id, step)
        self.died = False

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[[], None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        member = segment.get("member")
        if (
            member is not None
            and not self.died
            and member["call_id"] == self.dying[0]
            and len(self.member_calls(self.dying[0])) == self.dying[1]
        ):
            self.died = True
            heartbeat()
            self.calls.append(segment)
            await asyncio.sleep(24 * 3600)  # the dead worker's call never returns
        return await super().run_segment(segment, heartbeat=heartbeat, reserve=reserve)


async def _step_attempts(client: Client, workflow_id: str) -> list[int]:
    """The attempt of every `run_crew_segment` start in one workflow."""
    history = await client.get_workflow_handle(workflow_id).fetch_history()
    scheduled = {
        event.event_id: event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    }
    return [
        event.activity_task_started_event_attributes.attempt
        for event in history.events
        if event.HasField("activity_task_started_event_attributes")
        and scheduled[event.activity_task_started_event_attributes.scheduled_event_id]
        == "run_crew_segment"
    ]


@pytest.mark.crew_load
@pytest.mark.skipif(
    os.environ.get("TAMTREE_CREW_LOAD") != "1",
    reason="waits out the real 60 s step heartbeat timeout: TAMTREE_CREW_LOAD=1",
)
async def test_a_member_step_whose_worker_dies_is_run_again_and_nothing_else_is(
    env: WorkflowEnvironment,
) -> None:
    """Members run in parallel, locally: two members run at
    once; member `a`'s second step dies mid-call after its first step's tool
    ran. Only that step runs a second attempt — not member `b`'s steps, not the
    lead's — the tool is not run again, and the turn finishes. The runbook
     checks the same on a deployment.

    A history writes a retried step's start once, with its last attempt, so
    member `a`'s two steps read `[1, 2]`. It waits out the real step
    heartbeat timeout (60 s: time cannot skip while an activity runs), so it
    is gated with the load tests."""
    runner = _DyingStepRunner(
        [_parked(_delegate("a"), _delegate("b")), _FINAL],
        {
            "a": [_parked(_tool("a")), _answer("a done.")],
            "b": [_parked(_tool("b")), _answer("b done.")],
        },
        call_id="a",
        step=1,
    )
    tools = SlowTools()
    output = await _execute(env.client, _ctx(runner, tools), "run-member-dies")

    assert output.status == "succeeded"
    assert runner.died
    assert await _step_attempts(env.client, "wf-run-member-dies:m:1:a") == [1, 2]
    assert await _step_attempts(env.client, "wf-run-member-dies:m:1:b") == [1, 1]
    assert await _step_attempts(env.client, "wf-run-member-dies") == [1, 1]
    assert sorted(map(str, tools.keys)) == [
        "run:m:1:a:1:tool-a",
        "run:m:1:b:1:tool-b",
    ]  # each tool once


# -- member_threads: persistent ------------------------------------------------


async def test_a_persistent_member_keeps_one_thread_and_takes_one_task_at_a_time(
    env: WorkflowEnvironment,
) -> None:
    """`member_threads: persistent`: every delegation to a member runs on the
    member's one thread for this crew flow, so it sees its own earlier work.
    Two delegations to it in one step run one after the other, never at once:
    two writers on one thread would fork its history."""
    runner = CrewRunner(
        [_parked(_delegate("call-a"), _delegate("call-b")), _FINAL],
        {
            "call-a": [_parked(_tool("call-a")), _answer("A.")],
            "call-b": [_parked(_tool("call-b")), _answer("B.")],
        },
    )
    tools = SlowTools()
    flow = crew_flow(member_threads="persistent")
    output = await _execute(env.client, _ctx(runner, tools, flow=flow), "run-persist")

    assert output.status == "succeeded"
    threads = {call["thread_id"] for call in runner.calls if call.get("member") is not None}
    assert threads == {"flow-crew/agent/researcher"}
    assert tools.most == 1  # One task at a time, though the bound allows four


async def test_a_persistent_member_s_thread_carries_across_runs(
    env: WorkflowEnvironment,
) -> None:
    """A later turn (another run, another conversation) delegates to the same
    thread: what makes `@research continue` work."""
    flow = crew_flow(member_threads="persistent")
    seen: list[str] = []
    for run_id in ("run-persist-1", "run-persist-2"):
        runner = CrewRunner([_parked(_delegate("call-a")), _FINAL], {"call-a": [_answer("A.")]})
        await _execute(env.client, _ctx(runner, flow=flow), run_id)
        seen += [call["thread_id"] for call in runner.calls if call.get("member") is not None]
    assert seen == ["flow-crew/agent/researcher", "flow-crew/agent/researcher"]


async def test_different_persistent_members_still_run_side_by_side(
    env: WorkflowEnvironment,
) -> None:
    """The lock is per member: two members still work at once."""
    runner = CrewRunner(
        [_parked(_delegate("call-a", "researcher"), _delegate("call-b", "writer")), _FINAL],
        {
            "call-a": [_parked(_tool("call-a")), _answer("A.")],
            "call-b": [_parked(_tool("call-b")), _answer("B.")],
        },
    )
    tools = SlowTools()
    flow = crew_flow(member_threads="persistent")
    await _execute(env.client, _ctx(runner, tools, flow=flow), "run-persist-two")

    threads = {call["thread_id"] for call in runner.calls if call.get("member") is not None}
    assert threads == {"flow-crew/agent/researcher", "flow-crew/agent/writer"}
    assert tools.most == 2


def test_member_thread_id_has_one_builder() -> None:
    """Every member thread id is built by `member_thread_id`. A second
    builder would let one path forget `member_threads`, or put a thread
    where a privacy erase cannot find it."""
    import pathlib
    import re

    import tamtree_engine

    builders = re.compile(r"""f["'][^"']*\}/(m|agent)/\{""")
    found = []
    engine = pathlib.Path(tamtree_engine.__path__[0])
    for root in (engine, engine.parents[1] / "ai" / "tamtree_ai"):
        assert root.is_dir(), root
        for path in root.rglob("*.py"):
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if builders.search(line):
                    found.append(f"{path.name}:{number}")
    workflows = pathlib.Path(tamtree_engine.__path__[0], "workflows.py").read_text()
    helper = workflows[workflows.index("def member_thread_id(") :]
    helper = helper[: helper.index("\n\n\n")]
    assert len(found) == 3, found  # per call, persistent, persistent in an eval case
    assert all(name.startswith("workflows.py:") for name in found), found
    assert helper.count("/agent/{") == 2 and helper.count("/m/{") == 1


def test_an_eval_case_keeps_its_own_persistent_member_threads() -> None:
    """An eval case run never reads or writes a person's member threads, nor
    another case's; outside evals, nothing changes."""
    from tamtree_engine import CrewSpec
    from tamtree_engine.workflows import member_thread_id

    crew = CrewSpec.model_construct(member_threads="persistent")
    scoped = _run("run-e").model_copy(update={"member_thread_scope": "eval-1:case-1"})
    assert member_thread_id(scoped, crew, "research", 1, "c") == (
        "flow-crew/eval/eval-1:case-1/agent/research"
    )
    assert member_thread_id(_run("run-e"), crew, "research", 1, "c") == "flow-crew/agent/research"

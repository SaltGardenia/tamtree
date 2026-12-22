"""`EvalRunWorkflow` fans the suite's cases out as fresh child runs in
simulate mode and records the score through the `EvalGateway` seam.

The gateway (the server-side `tamtree_evals` bridge) is faked here — its real
implementation is exercised in `packages/server/tests/test_eval_gateway.py`;
what this file proves is the Temporal shape: the plan → fan-out → finalize
protocol, real child `CrewWorkflow` runs started cross-namespace-style
through the injected runs client with `simulate=True`, per-case fail-closed
behavior, and the plan-failure path marking the eval run failed."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    CaseTurnResult,
    CaseTurnRun,
    CrewRunInput,
    EngineSettings,
    EvalCaseOutcome,
    EvalCaseRunInput,
    EvalPlan,
    EvalRunInput,
    EvalRunOutput,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    OnlineEvalTarget,
    OnlineEvalTickInput,
    OnlineJudgeOutcome,
    OnlineRollupResult,
    OnlineSampleRun,
    RunOutput,
    RuntimeContext,
    StepRecord,
    UsageTotals,
)
from tamtree_engine.activities.evals import EvalActivities
from tamtree_engine.lifecycle import RunLifecycleStatus
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.evals import EvalRunWorkflow, OnlineEvalWorkflow
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.errors import TamtreeRunError
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment

from .poll_store_stubs import PollStoreStubs

WS = "11111111-1111-1111-1111-111111111111"


class AgentRootNode:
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
        raise NotImplementedError


def crew_flow() -> FlowDefinition:
    return FlowDefinition.model_validate(
        {
            "flow_type": "crew",
            "nodes": [
                {"id": "lead", "type": "test.agent_root", "position": (0.0, 0.0), "params": {}}
            ],
            "connections": [],
            "nodes_in_order": ["lead"],
        }
    )


class AnswerRunner:
    """SegmentRunner double: every segment is an immediate final answer;
    records each `CrewSegmentInput` dump so the test can assert the child
    runs carried `simulate=True`."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        heartbeat()
        self.calls.append(segment)
        return {"kind": "final_answer", "turns_used": 1, "answer": "done"}

    async def extract_memory(self, payload: dict[str, Any]) -> None:
        return None

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        return None


class NullRunStore(PollStoreStubs):
    async def transition_run(
        self,
        workspace_id: str,
        run_id: str,
        status: RunLifecycleStatus,
        *,
        error: dict[str, str] | None = None,
        output_ref: str | None = None,
    ) -> None:
        return None

    async def record_step(self, record: StepRecord) -> None:
        return None

    async def budget_exceeded(self, workspace_id: str) -> bool:
        return False

    async def usage_totals(self, workspace_id: str, run_id: str) -> UsageTotals:
        return UsageTotals()

    async def clear_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str
    ) -> None:
        return None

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


class FakeEvalGateway:
    """EvalGateway double: real child runs, scripted evaluation. A case id
    listed in `broken_cases` raises from `evaluate_case_run` (the workflow
    must fail that case closed, not the eval run). The online methods
    are scripted the same way (`online_*` attributes)."""

    def __init__(self, case_ids: list[str], *, broken_cases: set[str] | None = None) -> None:
        self.case_ids = case_ids
        self.broken_cases = broken_cases or set()
        self.created: dict[str, str] = {}  # case_id -> run_id
        # case_id -> [(message, conversation_id)]: a case of several turns.
        self.conversations: dict[str, list[tuple[str, str]]] = {}
        self.evaluated: list[dict[str, Any]] = []
        self.recorded: list[dict[str, Any]] = []
        self.fail_plan: str | None = None
        # Online quality scripting
        self.online_targets: list[OnlineEvalTarget] = []
        self.online_samples: dict[str, list[OnlineSampleRun]] = {}  # ws -> runs
        self.online_sampling_broken: set[str] = set()  # ws ids whose sampler raises
        self.online_judge_broken: set[str] = set()  # run ids whose judge raises
        self.online_judged: list[dict[str, Any]] = []
        self.online_rollups: list[dict[str, Any]] = []
        self.online_alerts: dict[str, list[str]] = {}  # ws -> newly alerting versions

    async def load_plan(self, workspace_id: str, eval_run_id: str) -> EvalPlan:
        if self.fail_plan is not None:
            raise ValueError(self.fail_plan)
        return EvalPlan(
            workspace_id=workspace_id,
            eval_run_id=eval_run_id,
            flow_id="flow-crew",
            flow_version=1,
            flow_type="crew",
            task_queue=TQ_DEFAULT,
            judge_profile_name="suite-judge",
            case_ids=list(self.case_ids),
        )

    async def create_case_run(
        self,
        workspace_id: str,
        *,
        eval_run_id: str,
        case_id: str,
        flow_id: str,
        flow_version: int,
        turn: int = 0,
    ) -> str | CaseTurnRun:
        if case_id in self.conversations:
            key = f"{case_id}:t{turn}"
            self.created.setdefault(key, str(uuid.uuid4()))
            message, conversation = self.conversations[case_id][turn]
            return CaseTurnRun(
                run_id=self.created[key],
                message=message,
                conversation_id=conversation,
                turns=len(self.conversations[case_id]),
            )
        if case_id not in self.created:  # idempotent per (eval_run, case)
            # Fresh uuid per case (memoized): unique across the module's
            # shared Temporal env, stable across activity retries.
            self.created[case_id] = str(uuid.uuid4())
        return self.created[case_id]

    async def evaluate_case_run(
        self,
        workspace_id: str,
        *,
        case_id: str,
        run_id: str,
        judge_profile_name: str | None,
        run_status: str,
        run_error: str | None = None,
        answer: str | None = None,
        turns: list[CaseTurnResult] | None = None,
    ) -> EvalCaseOutcome:
        if case_id in self.broken_cases:
            raise RuntimeError(f"evaluation exploded for {case_id}")
        self.evaluated.append(
            {
                "case_id": case_id,
                "run_id": run_id,
                "judge_profile_name": judge_profile_name,
                "run_status": run_status,
                "answer": answer,
                "turns": [t.run_id for t in turns or []],
            }
        )
        return EvalCaseOutcome(
            case_id=case_id,
            run_id=run_id,
            passed=run_status == "succeeded" and answer == "done",
        )

    async def record_results(
        self,
        workspace_id: str,
        eval_run_id: str,
        *,
        outcomes: list[EvalCaseOutcome],
        error: str | None = None,
    ) -> float:
        passed = sum(1 for outcome in outcomes if outcome.passed)
        score = passed / len(outcomes) if outcomes else 0.0
        self.recorded.append(
            {"eval_run_id": eval_run_id, "outcomes": list(outcomes), "error": error}
        )
        return score if error is None else 0.0

    # -- Online quality ---------------------------------------------------

    async def list_online_targets(self) -> list[OnlineEvalTarget]:
        return list(self.online_targets)

    async def sample_online_runs(
        self, workspace_id: str, *, sample_pct: float, lookback_hours: float
    ) -> list[OnlineSampleRun]:
        if workspace_id in self.online_sampling_broken:
            raise RuntimeError(f"sampling exploded for {workspace_id}")
        return list(self.online_samples.get(workspace_id, []))

    async def judge_online_sample(
        self, workspace_id: str, *, run_id: str, flow_id: str, flow_version: int
    ) -> OnlineJudgeOutcome:
        if run_id in self.online_judge_broken:
            raise RuntimeError(f"judge exploded for {run_id}")
        self.online_judged.append(
            {
                "workspace_id": workspace_id,
                "run_id": run_id,
                "flow_id": flow_id,
                "flow_version": flow_version,
            }
        )
        return OnlineJudgeOutcome(run_id=run_id, score=0.75)

    async def rollup_quality(self, workspace_id: str, *, drift_delta: float) -> OnlineRollupResult:
        self.online_rollups.append({"workspace_id": workspace_id, "drift_delta": drift_delta})
        alerts = self.online_alerts.get(workspace_id, [])
        return OnlineRollupResult(rollups=len(alerts), drift_alerts=list(alerts))


def _runtime(gateway: FakeEvalGateway, runner: AnswerRunner) -> RuntimeContext:
    registry = PluginRegistry()
    root = AgentRootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    return RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({("flow-crew", 1): crew_flow()}),
        runs=NullRunStore(),
        crew=runner,
        evals=gateway,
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


async def _execute(client: Client, ctx: RuntimeContext, eval_run_id: str) -> EvalRunOutput:
    async with create_worker(client, ctx, TQ_DEFAULT, eval_runs_client=client):
        return await client.execute_workflow(
            EvalRunWorkflow.run,
            EvalRunInput(workspace_id=WS, eval_run_id=eval_run_id),
            id=f"eval-run-{eval_run_id}",
            task_queue=TQ_DEFAULT,
        )


async def test_fan_out_runs_every_case_in_simulate_mode(client: Client) -> None:
    gateway = FakeEvalGateway(["case-1", "case-2"])
    runner = AnswerRunner()
    output = await _execute(client, _runtime(gateway, runner), "eval-1")

    assert output.status == "succeeded"
    assert output.cases == 2
    assert output.score == 1.0
    # Both cases got their own child run, and each child ran with simulate=True
    # and a run-scoped synthetic conversation (never a real thread).
    assert set(gateway.created) == {"case-1", "case-2"}
    assert len(runner.calls) == 2
    for segment in runner.calls:
        assert segment["run"]["simulate"] is True
        assert segment["run"]["conversation_id"] == segment["run"]["run_id"]
    # The evaluation saw the finished run: crew answer + suite judge profile.
    assert {item["case_id"] for item in gateway.evaluated} == {"case-1", "case-2"}
    for item in gateway.evaluated:
        assert item["run_status"] == "succeeded"
        assert item["answer"] == "done"
        assert item["judge_profile_name"] == "suite-judge"
    # The terminal write got every outcome.
    assert len(gateway.recorded) == 1
    assert gateway.recorded[0]["error"] is None
    assert all(outcome.passed for outcome in gateway.recorded[0]["outcomes"])


async def test_broken_case_fails_closed_without_failing_the_eval_run(client: Client) -> None:
    gateway = FakeEvalGateway(["case-1", "case-2"], broken_cases={"case-2"})
    output = await _execute(client, _runtime(gateway, AnswerRunner()), "eval-2")

    assert output.status == "succeeded"  # the eval run completes
    assert output.cases == 2
    assert output.score == 0.5  # the broken case scored as failed, not skipped
    outcomes = {o.case_id: o for o in gateway.recorded[0]["outcomes"]}
    assert outcomes["case-1"].passed
    assert not outcomes["case-2"].passed
    # An unclassified gateway crash is ours, so the detail a workspace
    # reads is the sanitized sentence plus the ref that resolves to the full
    # traceback — never the raw exception text.
    detail = outcomes["case-2"].detail or ""
    assert "evaluation exploded" not in detail
    assert "ERR-" in detail


async def test_plan_failure_marks_the_eval_run_failed(client: Client) -> None:
    gateway = FakeEvalGateway(["case-1"])
    gateway.fail_plan = "flow no longer exists"
    with pytest.raises(WorkflowFailureError):
        await _execute(client, _runtime(gateway, AnswerRunner()), "eval-3")
    assert len(gateway.recorded) == 1
    # The eval run is still marked failed; the recorded reason is the
    # classified, sanitized one with a ref for the operator lookup.
    assert gateway.recorded[0]["error"] is not None
    assert "flow no longer exists" not in gateway.recorded[0]["error"]
    assert "ERR-" in gateway.recorded[0]["error"]
    assert gateway.recorded[0]["outcomes"] == []


async def test_case_run_creation_is_idempotent_across_retries(client: Client) -> None:
    """A transient evaluate failure retries the whole case activity; the
    second attempt must reuse the original child run (same run id), not
    start a second one.

    The outage is raised as a *classified* transient: after the error
    boundary, only `transient.*` is retried — an unclassified crash fails once
    on purpose, because retrying an unknown deterministic bug is the failure
    mode the boundary exists to end.
    """

    class FlakyGateway(FakeEvalGateway):
        def __init__(self) -> None:
            super().__init__(["case-1"])
            self.attempts = 0

        async def evaluate_case_run(self, *args: Any, **kwargs: Any) -> EvalCaseOutcome:
            self.attempts += 1
            if self.attempts == 1:
                raise TamtreeRunError.of("transient.database", "transient evaluation outage")
            return await super().evaluate_case_run(*args, **kwargs)

    gateway = FlakyGateway()
    runner = AnswerRunner()
    output = await _execute(client, _runtime(gateway, runner), "eval-4")
    assert output.status == "succeeded"
    assert gateway.attempts == 2
    # One child run, executed once: the retry replayed the completed
    # `run-<id>` workflow's result instead of running the flow again.
    assert len(gateway.created) == 1
    assert len(runner.calls) == 1
    assert runner.calls[0]["run"]["run_id"] == gateway.created["case-1"]


class _Handle:
    def __init__(self, output: RunOutput) -> None:
        self._output = output

    async def result(self) -> RunOutput:
        return self._output


class _TurnClient:
    """A runs-namespace client double: records each started run's input and
    answers it at once, failing the turn whose message is `fail_on`."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.started: list[CrewRunInput] = []
        self.fail_on = fail_on

    async def start_workflow(self, _run: Any, inp: CrewRunInput, **_kw: Any) -> _Handle:
        self.started.append(inp)
        if inp.resume_value == self.fail_on:
            return _Handle(RunOutput(run_id=inp.run_id, status="failed", error="over the limit"))
        return _Handle(RunOutput(run_id=inp.run_id, status="succeeded", answer="done"))


async def _run_case(gateway: FakeEvalGateway, client: _TurnClient, case_id: str) -> EvalCaseOutcome:
    """`run_eval_case` alone, in an activity environment: the turn loop is
    tested without a time-skipping server jumping the clock between turns."""

    async def factory() -> Any:
        return client

    activities = EvalActivities(_runtime(gateway, AnswerRunner()), runs_client_factory=factory)
    return await ActivityEnvironment().run(
        activities.run_eval_case,
        EvalCaseRunInput(
            workspace_id=WS,
            eval_run_id="eval-turns",
            case_id=case_id,
            flow_id="flow-crew",
            flow_version=1,
            flow_type="crew",
            task_queue=TQ_DEFAULT,
            judge_profile_name="suite-judge",
        ),
    )


async def test_a_case_of_several_turns_runs_each_turn_in_order() -> None:
    """Each turn is its own simulate-mode run opening on its message; turns
    of one topic share a thread, and members keep threads scoped to the
    case. The case is evaluated once, over every turn."""
    gateway = FakeEvalGateway(["case-t"])
    topic_1, topic_2 = str(uuid.uuid4()), str(uuid.uuid4())
    gateway.conversations["case-t"] = [
        ("the vendor is Acme", topic_1),
        ("thanks", topic_1),
        ("which vendor?", topic_2),
    ]
    client = _TurnClient()
    outcome = await _run_case(gateway, client, "case-t")

    assert outcome.passed
    runs = [gateway.created[f"case-t:t{i}"] for i in range(3)]
    assert [inp.run_id for inp in client.started] == runs
    assert [inp.resume_value for inp in client.started] == [
        "the vendor is Acme",
        "thanks",
        "which vendor?",
    ]
    assert [inp.conversation_id for inp in client.started] == [topic_1, topic_1, topic_2]
    assert {inp.member_thread_scope for inp in client.started} == {"eval-turns:case-t"}
    assert all(inp.simulate for inp in client.started)
    (evaluated,) = gateway.evaluated
    assert evaluated["run_id"] == runs[-1]
    assert evaluated["turns"] == runs


async def test_a_failed_turn_fails_the_case_and_stops_it() -> None:
    gateway = FakeEvalGateway(["case-f"])
    conversation = str(uuid.uuid4())
    gateway.conversations["case-f"] = [
        ("hi", conversation),
        ("boom", conversation),
        ("never", conversation),
    ]
    client = _TurnClient(fail_on="boom")
    outcome = await _run_case(gateway, client, "case-f")

    assert not outcome.passed
    assert outcome.detail == "turn 2: case run failed: over the limit"
    assert outcome.run_id == gateway.created["case-f:t1"]
    assert [inp.resume_value for inp in client.started] == ["hi", "boom"]
    assert gateway.evaluated == []


# -- OnlineEvalWorkflow ---------------------------------------------------


async def _tick(client: Client, gateway: FakeEvalGateway, tick_id: str) -> Any:
    ctx = _runtime(gateway, AnswerRunner())
    async with create_worker(client, ctx, TQ_DEFAULT, eval_runs_client=client):
        return await client.execute_workflow(
            OnlineEvalWorkflow.run,
            OnlineEvalTickInput(lookback_hours=2.0),
            id=f"online-eval-{tick_id}",
            task_queue=TQ_DEFAULT,
        )


async def test_online_tick_samples_judges_and_rolls_up(client: Client) -> None:
    ws_a, ws_b = str(uuid.uuid4()), str(uuid.uuid4())
    gateway = FakeEvalGateway([])
    gateway.online_targets = [
        OnlineEvalTarget(workspace_id=ws_a, sample_pct=25.0, drift_delta=0.2),
        OnlineEvalTarget(workspace_id=ws_b, sample_pct=100.0, drift_delta=0.1),
    ]
    gateway.online_samples = {
        ws_a: [
            OnlineSampleRun(run_id="run-1", flow_id="flow-1", flow_version=3),
            OnlineSampleRun(run_id="run-2", flow_id="flow-1", flow_version=3),
        ]
    }
    gateway.online_alerts = {ws_a: ["flow-1:3"]}

    result = await _tick(client, gateway, "tick-1")

    assert result.workspaces == 2
    assert result.sampled == 2
    assert result.judged == 2
    assert result.drift_alerts == 1
    assert {judged["run_id"] for judged in gateway.online_judged} == {"run-1", "run-2"}
    assert gateway.online_judged[0]["flow_version"] == 3
    # The rollup runs for every target — even the zero-sample workspace: the
    # drift window is trailing, so it can newly trip on a quiet tick.
    assert {(r["workspace_id"], r["drift_delta"]) for r in gateway.online_rollups} == {
        (ws_a, 0.2),
        (ws_b, 0.1),
    }


async def test_online_judge_failure_drops_the_sample_only(client: Client) -> None:
    ws = str(uuid.uuid4())
    gateway = FakeEvalGateway([])
    gateway.online_targets = [OnlineEvalTarget(workspace_id=ws, sample_pct=100.0)]
    gateway.online_samples = {
        ws: [
            OnlineSampleRun(run_id="run-ok", flow_id="flow-1", flow_version=1),
            OnlineSampleRun(run_id="run-bad", flow_id="flow-1", flow_version=1),
        ]
    }
    gateway.online_judge_broken = {"run-bad"}

    result = await _tick(client, gateway, "tick-2")

    # The broken sample is dropped (re-offered by the next tick's anti-join);
    # the tick itself succeeds and still rolls up.
    assert result.sampled == 2
    assert result.judged == 1
    assert [judged["run_id"] for judged in gateway.online_judged] == ["run-ok"]
    assert len(gateway.online_rollups) == 1


async def test_online_sampling_failure_skips_only_that_workspace(client: Client) -> None:
    ws_broken, ws_ok = str(uuid.uuid4()), str(uuid.uuid4())
    gateway = FakeEvalGateway([])
    gateway.online_targets = [
        OnlineEvalTarget(workspace_id=ws_broken, sample_pct=50.0),
        OnlineEvalTarget(workspace_id=ws_ok, sample_pct=50.0),
    ]
    gateway.online_sampling_broken = {ws_broken}
    gateway.online_samples = {
        ws_ok: [OnlineSampleRun(run_id="run-1", flow_id="flow-2", flow_version=2)]
    }

    result = await _tick(client, gateway, "tick-3")

    assert result.workspaces == 2
    assert result.sampled == 1
    assert result.judged == 1
    # No rollup for the workspace whose sampler failed — nothing new landed.
    assert [r["workspace_id"] for r in gateway.online_rollups] == [ws_ok]

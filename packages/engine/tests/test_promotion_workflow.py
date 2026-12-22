"""`PromotionWorkflow` runs one `EvalRunWorkflow` per gate-attached
suite, then activates (or blocks) the candidate version through the
`PromotionGateway` finalize seam.

The gateways are faked here — `PgPromotionGateway`'s real activation is
exercised in `packages/server/tests/test_promotion_gateway.py`. What this
file proves is the Temporal shape: every gate's eval run is executed, a gate
whose eval run *raises* never aborts the workflow (finalize still decides,
fail-closed), and the finalize verdict flows back."""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    EvalCaseOutcome,
    EvalPlan,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    OnlineEvalTarget,
    OnlineJudgeOutcome,
    OnlineRollupResult,
    OnlineSampleRun,
    PromotionGateItem,
    PromotionInput,
    PromotionOutcome,
    RuntimeContext,
    StepRecord,
    UsageTotals,
)
from tamtree_engine.lifecycle import RunLifecycleStatus
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.evals import PromotionWorkflow
from tamtree_kernel import PluginRegistry
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .poll_store_stubs import PollStoreStubs

WS = "11111111-1111-1111-1111-111111111111"


class AnswerRunner:
    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        heartbeat()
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
    """EvalGateway double: each eval run has no cases (so no child runs), so
    it just finalizes. An eval-run id in `fail_runs` fails plan loading — the
    real fail-closed signal a gate reads."""

    def __init__(self, *, fail_runs: set[str] | None = None) -> None:
        self.fail_runs = fail_runs or set()
        self.finalized: list[str] = []

    async def load_plan(self, workspace_id: str, eval_run_id: str) -> EvalPlan:
        if eval_run_id in self.fail_runs:
            raise ValueError(f"plan gone for {eval_run_id}")
        return EvalPlan(
            workspace_id=workspace_id,
            eval_run_id=eval_run_id,
            flow_id="flow-crew",
            flow_version=1,
            flow_type="crew",
            task_queue=TQ_DEFAULT,
            case_ids=[],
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
    ) -> str:
        raise NotImplementedError  # no cases fan out in these tests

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
        turns: Any = None,
    ) -> EvalCaseOutcome:
        raise NotImplementedError  # no cases fan out in these tests

    async def record_results(
        self,
        workspace_id: str,
        eval_run_id: str,
        *,
        outcomes: list[EvalCaseOutcome],
        error: str | None = None,
    ) -> float:
        self.finalized.append(eval_run_id)
        return 0.0 if error is not None else 1.0

    # Online quality: not exercised by promotion gates.

    async def list_online_targets(self) -> list[OnlineEvalTarget]:
        raise NotImplementedError

    async def sample_online_runs(
        self, workspace_id: str, *, sample_pct: float, lookback_hours: float
    ) -> list[OnlineSampleRun]:
        raise NotImplementedError

    async def judge_online_sample(
        self, workspace_id: str, *, run_id: str, flow_id: str, flow_version: int
    ) -> OnlineJudgeOutcome:
        raise NotImplementedError

    async def rollup_quality(self, workspace_id: str, *, drift_delta: float) -> OnlineRollupResult:
        raise NotImplementedError


class FakePromotionGateway:
    def __init__(self, *, published: bool) -> None:
        self.published = published
        self.calls: list[dict[str, Any]] = []

    async def finalize_promotion(
        self,
        workspace_id: str,
        *,
        flow_id: str,
        version_id: str,
        candidate_version: int,
        gates: list[PromotionGateItem],
    ) -> PromotionOutcome:
        self.calls.append(
            {
                "flow_id": flow_id,
                "version_id": version_id,
                "candidate_version": candidate_version,
                "gates": [(g.eval_run_id, g.suite_id, g.threshold) for g in gates],
            }
        )
        return PromotionOutcome(
            published=self.published,
            eval_score=0.95 if self.published else 0.4,
            results=[],
        )


def _runtime(evals: FakeEvalGateway, promotions: FakePromotionGateway) -> RuntimeContext:
    return RuntimeContext(
        registry=PluginRegistry(),
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({}),
        runs=NullRunStore(),
        crew=AnswerRunner(),
        evals=evals,
        promotions=promotions,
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


async def _execute(
    client: Client, ctx: RuntimeContext, inp: PromotionInput, *, wf_id: str
) -> PromotionOutcome:
    async with create_worker(client, ctx, TQ_DEFAULT, eval_runs_client=client):
        return await client.execute_workflow(
            PromotionWorkflow.run, inp, id=wf_id, task_queue=TQ_DEFAULT
        )


def _input(gates: list[PromotionGateItem]) -> PromotionInput:
    return PromotionInput(
        workspace_id=WS,
        flow_id="flow-1",
        version_id="ver-1",
        candidate_version=2,
        gates=gates,
    )


async def test_every_gate_runs_then_finalize_activates(client: Client) -> None:
    evals = FakeEvalGateway()
    promotions = FakePromotionGateway(published=True)
    gates = [
        PromotionGateItem(eval_run_id="er-1", suite_id="suite-1", threshold=0.9),
        PromotionGateItem(eval_run_id="er-2", suite_id="suite-2", threshold=0.8),
    ]
    outcome = await _execute(client, _runtime(evals, promotions), _input(gates), wf_id="promo-1")

    assert outcome.published is True
    assert outcome.eval_score == 0.95
    # Both suites' eval runs executed.
    assert set(evals.finalized) == {"er-1", "er-2"}
    # Finalize saw every gate (id, suite, threshold) for the candidate version.
    assert len(promotions.calls) == 1
    call = promotions.calls[0]
    assert call["candidate_version"] == 2
    assert call["version_id"] == "ver-1"
    assert set(call["gates"]) == {("er-1", "suite-1", 0.9), ("er-2", "suite-2", 0.8)}


async def test_finalize_can_block(client: Client) -> None:
    promotions = FakePromotionGateway(published=False)
    gates = [PromotionGateItem(eval_run_id="er-3", suite_id="suite-1", threshold=0.9)]
    outcome = await _execute(
        client, _runtime(FakeEvalGateway(), promotions), _input(gates), wf_id="promo-2"
    )
    assert outcome.published is False
    assert outcome.eval_score == 0.4


async def test_failed_eval_run_does_not_abort_the_gate(client: Client) -> None:
    """A gate whose eval run raises (plan-load failure) must not abort the
    workflow — finalize still runs and reads the terminal eval_runs row
    (fail-closed)."""
    evals = FakeEvalGateway(fail_runs={"er-4"})
    promotions = FakePromotionGateway(published=False)
    gates = [
        PromotionGateItem(eval_run_id="er-4", suite_id="suite-1", threshold=0.9),
        PromotionGateItem(eval_run_id="er-5", suite_id="suite-2", threshold=0.9),
    ]
    outcome = await _execute(client, _runtime(evals, promotions), _input(gates), wf_id="promo-3")

    # The healthy gate still ran; the broken one raised but was swallowed.
    assert "er-5" in evals.finalized
    # Finalize still decided, with both gates present.
    assert len(promotions.calls) == 1
    assert {g[0] for g in promotions.calls[0]["gates"]} == {"er-4", "er-5"}
    assert outcome.published is False

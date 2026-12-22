"""Eval-run activities (tamtree-system): plan loading, the
per-case fan-out, and the terminal score write.

Everything catalog-shaped (assertion parsing, `evaluate_case`,
`suite_score`, the judge chat callable) lives behind the `EvalGateway` seam
implemented in the server — rule 4 forbids the engine importing
`tamtree_evals`. What lives here is Temporal-shaped: each case runs as a
fresh top-level run in the **runs** namespace (a Temporal child workflow
cannot cross namespaces, so `run_eval_case` starts it through a lazily
connected runs-namespace client and awaits it with heartbeats), in
**simulate mode** (`RunInput.simulate` — the harness mocks side-effecting
tools and records every tool call).
"""

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from typing import Any

from temporalio import activity
from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from tamtree_engine.activities.boundary import (
    run_error_boundary,
    worker_misconfigured,
)
from tamtree_engine.models import (
    CaseRunRefused,
    CaseTurnResult,
    CaseTurnRun,
    CrewRunInput,
    EvalCaseOutcome,
    EvalCaseRunInput,
    EvalPlan,
    EvalRunInput,
    FinalizeEvalRunInput,
    OnlineEvalTargets,
    OnlineJudgeInput,
    OnlineJudgeOutcome,
    OnlineRollupInput,
    OnlineRollupResult,
    OnlineSampleBatch,
    OnlineSampleRunsInput,
    RunInput,
    RunOutput,
)
from tamtree_engine.runtime import NAMESPACE_RUNS, RuntimeContext
from tamtree_engine.stores import EvalGateway

__all__ = ["EvalActivities"]

RunsClientFactory = Callable[[], Awaitable[Client]]

# How long one case's child run may take before the case fails closed and the
# child is cancelled (a simulate-mode run should never park on a human, but a
# crew that calls `request_human_input` anyway must not hang the eval).
CASE_RUN_TIMEOUT_S = 480.0
_POLL_S = 15.0


class EvalActivities:
    """Class-based activities receiving the boot-time RuntimeContext.

    `runs_client_factory` overrides how the runs-namespace client is built
    (tests inject the time-skipping environment's client); by default it
    connects to the worker's configured Temporal address on first use.
    """

    def __init__(
        self, ctx: RuntimeContext, *, runs_client_factory: RunsClientFactory | None = None
    ) -> None:
        self._ctx = ctx
        self._runs_client_factory = runs_client_factory
        self._runs_client: Client | None = None
        self._client_lock = asyncio.Lock()

    async def _client(self) -> Client:
        async with self._client_lock:
            if self._runs_client is None:
                if self._runs_client_factory is not None:
                    self._runs_client = await self._runs_client_factory()
                else:
                    from tamtree_engine.temporal import connect

                    self._runs_client = await connect(
                        self._ctx.settings.temporal_address, NAMESPACE_RUNS
                    )
        return self._runs_client

    @activity.defn
    @run_error_boundary
    async def load_eval_plan(self, inp: EvalRunInput) -> EvalPlan:
        """Read the eval run's suite/cases/flow coordinates and flip the row
        to `running` (the row was created by the API)."""
        gateway = self._ctx.evals
        if gateway is None:
            raise worker_misconfigured("an eval gateway")
        return await gateway.load_plan(inp.workspace_id, inp.eval_run_id)

    @activity.defn
    @run_error_boundary
    async def run_eval_case(self, inp: EvalCaseRunInput) -> EvalCaseOutcome:
        """One case: create its child run (idempotent), start the run
        workflow in the runs namespace in simulate mode, await the result
        (heartbeated, bounded), then evaluate the case's assertions against
        the finished run through the gateway. Fail-closed: a failed child
        run or a timeout is a failed case with detail, never a crash."""
        gateway = self._ctx.evals
        if gateway is None:
            raise worker_misconfigured("an eval gateway")
        activity.heartbeat()
        run_id = await gateway.create_case_run(
            inp.workspace_id,
            eval_run_id=inp.eval_run_id,
            case_id=inp.case_id,
            flow_id=inp.flow_id,
            flow_version=inp.flow_version,
        )
        if isinstance(run_id, CaseRunRefused):
            # The case no longer fits the flow it
            # runs against — it fails with what doesn't fit, before any run.
            return EvalCaseOutcome(case_id=inp.case_id, passed=False, detail=run_id.detail)
        if run_id is None:
            # The workspace's concurrent-run quota refused the child
            # run — the case fails closed, like any other child-run failure.
            return EvalCaseOutcome(
                case_id=inp.case_id,
                passed=False,
                detail="case run refused: the workspace has reached its concurrent-run limit",
            )
        if isinstance(run_id, CaseTurnRun):
            return await self._run_turns(inp, run_id)
        handle = await self._start_case_run(inp, run_id)
        output = await self._await_case_run(handle, CASE_RUN_TIMEOUT_S)
        if output is None:
            return EvalCaseOutcome(
                case_id=inp.case_id,
                run_id=run_id,
                passed=False,
                detail=f"case run timed out after {CASE_RUN_TIMEOUT_S:g}s",
            )
        return await gateway.evaluate_case_run(
            inp.workspace_id,
            case_id=inp.case_id,
            run_id=run_id,
            judge_profile_name=inp.judge_profile_name,
            run_status=output.status,
            run_error=output.error,
            answer=output.answer,
        )

    async def _run_turns(self, inp: EvalCaseRunInput, first: CaseTurnRun) -> EvalCaseOutcome:
        """A conversation case of several turns: each turn's run in order,
        each started once the one before has finished, then the case's
        assertions over all of them. The whole case shares one
        `CASE_RUN_TIMEOUT_S`. A turn that does not succeed fails the case,
        naming the turn; later turns never run."""
        gateway = self._ctx.evals
        assert gateway is not None  # checked by the caller
        deadline = time.monotonic() + CASE_RUN_TIMEOUT_S
        done: list[CaseTurnResult] = []
        turn: CaseTurnRun | str | CaseRunRefused | None = first
        for index in range(first.turns):
            if index:
                turn = await gateway.create_case_run(
                    inp.workspace_id,
                    eval_run_id=inp.eval_run_id,
                    case_id=inp.case_id,
                    flow_id=inp.flow_id,
                    flow_version=inp.flow_version,
                    turn=index,
                )
            run_id = done[-1].run_id if done else None
            if isinstance(turn, CaseRunRefused):
                detail = turn.detail
            elif not isinstance(turn, CaseTurnRun):
                detail = "case run refused: the workspace has reached its concurrent-run limit"
            else:
                handle = await self._start_case_run(
                    inp, turn.run_id, message=turn.message, conversation_id=turn.conversation_id
                )
                output = await self._await_case_run(handle, deadline - time.monotonic())
                run_id = turn.run_id
                if output is None:
                    detail = f"case run timed out after {CASE_RUN_TIMEOUT_S:g}s"
                elif output.status != "succeeded":
                    detail = f"case run {output.status}"
                    if output.error:
                        detail += f": {output.error}"
                else:
                    done.append(CaseTurnResult(run_id=turn.run_id, answer=output.answer))
                    continue
            return EvalCaseOutcome(
                case_id=inp.case_id,
                run_id=run_id,
                passed=False,
                detail=f"turn {index + 1}: {detail}",
            )
        return await gateway.evaluate_case_run(
            inp.workspace_id,
            case_id=inp.case_id,
            run_id=done[-1].run_id,
            judge_profile_name=inp.judge_profile_name,
            run_status="succeeded",
            answer=done[-1].answer,
            turns=done,
        )

    async def _start_case_run(
        self,
        inp: EvalCaseRunInput,
        run_id: str,
        *,
        message: str | None = None,
        conversation_id: str | None = None,
    ) -> WorkflowHandle[Any, RunOutput]:
        """Start the child run workflow — `CrewWorkflow` for crew flows (a
        run-scoped synthetic conversation keeps its checkpoints off any real
        thread), `PipelineWorkflow` for pipelines — idempotently by the
        standard `run-{id}` workflow id. REJECT_DUPLICATE means an activity
        retry that finds the child already ran (even to completion) replays
        its result instead of executing the flow a second time.

        A turn of a conversation case opens on `message` (the crew's first
        input) on `conversation_id`, shared by the turns of one topic. Every
        crew case keeps its members' persistent threads to itself."""
        # Local import: workflow classes register with the sandbox; the
        # activity only needs their run handles.
        from tamtree_engine.workflows.crew import CrewWorkflow
        from tamtree_engine.workflows.pipeline import PipelineWorkflow

        client = await self._client()
        try:
            if inp.flow_type == "crew":
                return await client.start_workflow(
                    CrewWorkflow.run,
                    CrewRunInput(
                        run_id=run_id,
                        flow_id=inp.flow_id,
                        flow_version=inp.flow_version,
                        workspace_id=inp.workspace_id,
                        # Run-scoped synthetic thread: the run id is a valid
                        # uuid, so `finalize_conversation`'s compare-and-swap
                        # matches zero conversation rows and no real thread
                        # is ever touched.
                        conversation_id=conversation_id or run_id,
                        resume_value=message,
                        simulate=True,
                        member_thread_scope=f"{inp.eval_run_id}:{inp.case_id}",
                    ),
                    id=f"run-{run_id}",
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    task_queue=inp.task_queue,
                )
            return await client.start_workflow(
                PipelineWorkflow.run,
                RunInput(
                    run_id=run_id,
                    flow_id=inp.flow_id,
                    flow_version=inp.flow_version,
                    workspace_id=inp.workspace_id,
                    simulate=True,
                ),
                id=f"run-{run_id}",
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                task_queue=inp.task_queue,
            )
        except WorkflowAlreadyStartedError:
            # At-least-once retry: the previous attempt already started it.
            return client.get_workflow_handle_for(
                PipelineWorkflow.run,  # result type only — RunOutput either way
                f"run-{run_id}",
            )

    @staticmethod
    async def _await_case_run(
        handle: WorkflowHandle[Any, RunOutput], timeout_s: float
    ) -> RunOutput | None:
        """Await the child run, heartbeating every poll so the activity's
        heartbeat window stays fed. After `timeout_s`, cancel the child (best
        effort) and return None — the case fails closed."""
        waiter = asyncio.ensure_future(handle.result())
        waited = 0.0
        try:
            while True:
                poll = max(0.0, min(_POLL_S, timeout_s - waited))
                done, _pending = await asyncio.wait({waiter}, timeout=poll)
                activity.heartbeat()
                if done:
                    return waiter.result()
                waited += poll
                if waited >= timeout_s:
                    waiter.cancel()
                    with contextlib.suppress(Exception):  # best-effort child cancel
                        await handle.cancel()
                    return None
        finally:
            if not waiter.done():
                waiter.cancel()

    @activity.defn
    @run_error_boundary
    async def finalize_eval_run(self, inp: FinalizeEvalRunInput) -> float:
        """Record the terminal eval run (weighted suite score + per-case
        results) on the `eval_runs` row. Idempotent."""
        gateway = self._ctx.evals
        if gateway is None:
            raise worker_misconfigured("an eval gateway")
        return await gateway.record_results(
            inp.workspace_id,
            inp.eval_run_id,
            outcomes=inp.outcomes,
            error=inp.error,
        )

    # -- Online quality ---------------------------------------------------

    def _online_gateway(self) -> EvalGateway:
        gateway = self._ctx.evals
        if gateway is None:
            raise worker_misconfigured("an eval gateway")
        return gateway

    @activity.defn
    @run_error_boundary
    async def list_online_targets(self) -> OnlineEvalTargets:
        """Workspaces with online sampling enabled, each with its rate and
        drift delta (workspace settings, read gateway-side)."""
        targets = await self._online_gateway().list_online_targets()
        return OnlineEvalTargets(targets=targets)

    @activity.defn
    @run_error_boundary
    async def sample_online_runs(self, inp: OnlineSampleRunsInput) -> OnlineSampleBatch:
        """Sample not-yet-judged completed prod runs from the lookback window
        (idempotent — the gateway anti-joins `online_eval_samples`)."""
        runs = await self._online_gateway().sample_online_runs(
            inp.workspace_id, sample_pct=inp.sample_pct, lookback_hours=inp.lookback_hours
        )
        return OnlineSampleBatch(workspace_id=inp.workspace_id, runs=runs)

    @activity.defn
    @run_error_boundary
    async def judge_online_sample(self, inp: OnlineJudgeInput) -> OnlineJudgeOutcome:
        """Judge one sampled run and record its `online_eval_samples` row.
        Fail-soft gateway-side: a judge failure lands as an error row."""
        return await self._online_gateway().judge_online_sample(
            inp.workspace_id,
            run_id=inp.run.run_id,
            flow_id=inp.run.flow_id,
            flow_version=inp.run.flow_version,
        )

    @activity.defn
    @run_error_boundary
    async def rollup_quality(self, inp: OnlineRollupInput) -> OnlineRollupResult:
        """Recompute `quality_rollups` from recent samples and flag drift
        against each version's promotion-gate baseline."""
        return await self._online_gateway().rollup_quality(
            inp.workspace_id, drift_delta=inp.drift_delta
        )

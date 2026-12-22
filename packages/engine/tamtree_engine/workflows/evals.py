"""Evaluation workflows: eval runs, promotions, online evals."""

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import (
    ActivityError,
    ChildWorkflowError,
    WorkflowAlreadyStartedError,
)

with workflow.unsafe.imports_passed_through():
    from tamtree_engine.activities.evals import EvalActivities
    from tamtree_engine.activities.promotions import PromotionActivities
    from tamtree_engine.models import (
        EvalCaseOutcome,
        EvalCaseRunInput,
        EvalRunInput,
        EvalRunOutput,
        FinalizeEvalRunInput,
        OnlineEvalTickInput,
        OnlineEvalTickResult,
        OnlineJudgeInput,
        OnlineJudgeOutcome,
        OnlineRollupInput,
        OnlineSampleRun,
        OnlineSampleRunsInput,
        PromotionInput,
        PromotionOutcome,
    )


from tamtree_engine.workflows._shared import (
    _HOUSEKEEPING_RETRY,
    _HOUSEKEEPING_TIMEOUT,
    _error_message,
)

# Per-case activity envelope — the child run itself is bounded by the
# activity's internal CASE_RUN_TIMEOUT_S; the start-to-close covers it plus
# the assertion pass (judge calls). One retry: run creation is idempotent per
# (eval_run_id, case_id) and the child workflow id is deterministic.
_EVAL_CASE_TIMEOUT = timedelta(minutes=10)
_EVAL_CASE_RETRY = RetryPolicy(maximum_attempts=2)
_EVAL_FAN_OUT = 4  # concurrent case runs per eval run


@workflow.defn
class EvalRunWorkflow:
    """Offline evals (tamtree-system): fan the suite's cases out as
    fresh child runs of the target flow in **simulate mode** (the harness
    mocks side-effecting tools — never real effects), evaluate each finished
    run against the case's assertions, and record the weighted suite score
    on the `eval_runs` row. A failing case never fails the eval run — it
    lands as a failed outcome (fail-closed); only a plan-load failure marks
    the whole eval run `failed`."""

    @workflow.run
    async def run(self, inp: EvalRunInput) -> EvalRunOutput:
        try:
            plan = await workflow.execute_activity_method(
                EvalActivities.load_eval_plan,
                inp,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError as error:
            await workflow.execute_activity_method(
                EvalActivities.finalize_eval_run,
                FinalizeEvalRunInput(
                    workspace_id=inp.workspace_id,
                    eval_run_id=inp.eval_run_id,
                    error=_error_message(error),
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            raise

        semaphore = asyncio.Semaphore(_EVAL_FAN_OUT)

        async def _one_case(case_id: str) -> EvalCaseOutcome:
            async with semaphore:
                try:
                    return await workflow.execute_activity_method(
                        EvalActivities.run_eval_case,
                        EvalCaseRunInput(
                            workspace_id=plan.workspace_id,
                            eval_run_id=plan.eval_run_id,
                            case_id=case_id,
                            flow_id=plan.flow_id,
                            flow_version=plan.flow_version,
                            flow_type=plan.flow_type,
                            task_queue=plan.task_queue,
                            judge_profile_name=plan.judge_profile_name,
                        ),
                        start_to_close_timeout=_EVAL_CASE_TIMEOUT,
                        heartbeat_timeout=timedelta(seconds=60),
                        retry_policy=_EVAL_CASE_RETRY,
                    )
                except ActivityError as error:
                    # Fail-closed: an uncheckable case fails with
                    # detail — it never passes and never fails the eval run.
                    return EvalCaseOutcome(
                        case_id=case_id, passed=False, detail=_error_message(error)
                    )

        outcomes = list(await asyncio.gather(*(_one_case(case_id) for case_id in plan.case_ids)))
        score = await workflow.execute_activity_method(
            EvalActivities.finalize_eval_run,
            FinalizeEvalRunInput(
                workspace_id=inp.workspace_id, eval_run_id=inp.eval_run_id, outcomes=outcomes
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        return EvalRunOutput(
            eval_run_id=inp.eval_run_id,
            status="succeeded",
            score=score,
            cases=len(outcomes),
        )


# Promotion gate: activation is a quick DB write plus (for an active flow)
# Temporal-Schedule re-registration; idempotent, so retries are safe.
_PROMOTION_FINALIZE_TIMEOUT = timedelta(seconds=60)


@workflow.defn
class PromotionWorkflow:
    """Promotion gate (tamtree-system): run one `EvalRunWorkflow` per
    gate-attached suite against the candidate flow version (child workflows in
    this namespace), then — through the `PromotionGateway` finalize activity —
    **activate** the candidate only when every suite scored `>= threshold`,
    else leave it `blocked`. The candidate `flow_versions` row and the
    per-suite `eval_runs` rows are created API-side before dispatch, so this
    workflow just orchestrates: run each eval run (idempotent by its
    deterministic id), then finalize.

    Fail-closed: a child eval run that *raises* (only a plan-load failure does
    — a failing case never fails its eval run) still leaves a terminal
    `eval_runs` row, which finalize reads as a failed gate. So a raised child
    never aborts the gate; the version simply does not publish."""

    @workflow.run
    async def run(self, inp: PromotionInput) -> PromotionOutcome:
        for gate in inp.gates:
            try:
                await workflow.execute_child_workflow(
                    EvalRunWorkflow.run,
                    EvalRunInput(workspace_id=inp.workspace_id, eval_run_id=gate.eval_run_id),
                    id=f"eval-run-{gate.eval_run_id}",
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                )
            except (ChildWorkflowError, WorkflowAlreadyStartedError):
                # A plan-load failure marked its eval_runs row `failed`; a
                # replay may find the child already ran. Either way finalize
                # reads the terminal row and fails the gate closed.
                workflow.logger.warning("promotion gate eval run did not succeed", exc_info=True)
        return await workflow.execute_activity_method(
            PromotionActivities.finalize_promotion,
            inp,
            start_to_close_timeout=_PROMOTION_FINALIZE_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


# Online quality: one judge model call per sample; the rollup is a pair
# of aggregate statements. Judge failures are recorded gateway-side (fail-soft
# error rows), so a raised judge activity means infrastructure trouble — retry
# once, then drop the sample (the anti-join re-offers the run next tick).
_ONLINE_JUDGE_TIMEOUT = timedelta(seconds=120)
_ONLINE_JUDGE_RETRY = RetryPolicy(maximum_attempts=2)
_ONLINE_FAN_OUT = 4  # concurrent judge calls per workspace


@workflow.defn
class OnlineEvalWorkflow:
    """Online quality (tamtree-system): the hourly Temporal-Schedule
    tick. For every workspace with sampling enabled (`online_eval_sample_pct`
    setting): sample N% of the window's completed prod runs, judge each
    sample against the workspace's eval judge profile, recompute the
    per-(flow, version, day) `quality_rollups`, and flag drift when a
    version's 7-day rolling score drops more than the configured delta below
    its promotion-gate baseline.

    Fail-soft throughout — online eval observes production, it never blocks
    it. A workspace whose sampling or rollup raises is skipped this tick (the
    idempotent sampler catches its window up on the next one); a failed judge
    call drops that sample the same way."""

    @workflow.run
    async def run(self, inp: OnlineEvalTickInput) -> OnlineEvalTickResult:
        targets = await workflow.execute_activity_method(
            EvalActivities.list_online_targets,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        result = OnlineEvalTickResult(workspaces=len(targets.targets))
        for target in targets.targets:
            try:
                batch = await workflow.execute_activity_method(
                    EvalActivities.sample_online_runs,
                    OnlineSampleRunsInput(
                        workspace_id=target.workspace_id,
                        sample_pct=target.sample_pct,
                        lookback_hours=inp.lookback_hours,
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
            except ActivityError:
                workflow.logger.warning(
                    "online eval sampling failed; skipping workspace this tick", exc_info=True
                )
                continue
            result.sampled += len(batch.runs)

            semaphore = asyncio.Semaphore(_ONLINE_FAN_OUT)

            async def _judge(
                run: OnlineSampleRun,
                workspace_id: str,
                semaphore: asyncio.Semaphore = semaphore,
            ) -> OnlineJudgeOutcome | None:
                async with semaphore:
                    try:
                        return await workflow.execute_activity_method(
                            EvalActivities.judge_online_sample,
                            OnlineJudgeInput(workspace_id=workspace_id, run=run),
                            start_to_close_timeout=_ONLINE_JUDGE_TIMEOUT,
                            retry_policy=_ONLINE_JUDGE_RETRY,
                        )
                    except ActivityError:
                        return None  # unsampled: re-offered by the next tick's anti-join

            outcomes = await asyncio.gather(
                *(_judge(run, target.workspace_id) for run in batch.runs)
            )
            result.judged += sum(1 for outcome in outcomes if outcome is not None)

            # Roll up even with zero fresh samples: drift tracks a trailing
            # 7-day window, so it can newly trip on a quiet day.
            try:
                rollup = await workflow.execute_activity_method(
                    EvalActivities.rollup_quality,
                    OnlineRollupInput(
                        workspace_id=target.workspace_id, drift_delta=target.drift_delta
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
            except ActivityError:
                workflow.logger.warning(
                    "online eval rollup failed; skipping workspace this tick", exc_info=True
                )
                continue
            result.drift_alerts += len(rollup.drift_alerts)
        return result

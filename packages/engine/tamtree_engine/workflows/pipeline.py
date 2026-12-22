"""`PipelineWorkflow`: one flow run, step by step; the error flow it starts and the
callback delivery it hands off to.
"""

import asyncio
import contextlib
from datetime import datetime, timedelta
from typing import Any, Literal

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    CancelledError,
    ChildWorkflowError,
    WorkflowAlreadyStartedError,
    is_cancelled_exception,
)

with workflow.unsafe.imports_passed_through():
    from tamtree_kernel.errors import RunError

    from tamtree_engine.activities.boundary import findings_of
    from tamtree_engine.activities.pipeline import PipelineActivities
    from tamtree_engine.models import (
        MAX_NESTING_DEPTH,
        AsyncGuardrailInput,
        CallbackEvent,
        CollectLoopIterationInput,
        CrewRunInput,
        EmitOutputInput,
        ErrorRunInput,
        EvaluateLoopConditionInput,
        FinalizeLoopOutputInput,
        FinalizeRunInput,
        HumanMessage,
        LoopFailure,
        LoopPassRecord,
        NodeStepInput,
        ParkForApprovalInput,
        PersistCrewNodeOutputInput,
        PersistErrorOutputInput,
        PersistSubflowNodeOutputInput,
        PlanNode,
        PrepareWaitInput,
        ResumeFromApprovalInput,
        ResumeSignal,
        ResumeStepInput,
        RunInput,
        RunOutput,
        StageCrewInput,
        StageLoopIterationInput,
        StageSubflowInput,
        StepResult,
        SuspensionInfo,
        WaitingStepInput,
        WorkflowPlan,
    )
    from tamtree_engine.suspension import next_poll_interval

from tamtree_engine.workflows._shared import (
    _HOUSEKEEPING_RETRY,
    _HOUSEKEEPING_TIMEOUT,
    _TRANSIENT_RETRY,
    _error_message,
    _failed_unless_cancelled,
    _is_tenant_fault,
    _run_async_guardrails,
    _run_error,
)

# 60 s x 5, the activity-catalog row for `emit_output`.
# Backoff is Temporal's default (1 s, doubling), so five tries span about
# 15 s of waiting plus the attempts themselves.
_EMIT_TIMEOUT = timedelta(seconds=60)
_EMIT_RETRY = RetryPolicy(maximum_attempts=5)
# Marks the histories that may start a delivery workflow.
_CALLBACKS_PATCH = "engine-api-callbacks"
# sheet-records: a failed or cancelled run gives back the records it took. A new
# activity in `_finalize`, so runs already in flight replay without it.
_RELEASE_CLAIMS_PATCH = "records-release-claims"
# A crew step's child carries `untrusted_channel` from
# the run's trigger, which `stage_crew_input` now reports. A pipeline already
# past that activity when the release lands replays without reading it.
_CREW_NODE_TRUST_PATCH = "crew-node-trigger-trust"


async def _start_error_flow(
    inp: RunInput,
    error_flow_id: str | None,
    *,
    failed_node_id: str | None,
    message: str | None,
) -> None:
    """Error workflows: after a *top-level* run finalizes `failed`,
    dispatch one run of the flow's on-failure handler with the error payload
    (`ScheduleFireWorkflow` pattern — run row from an activity, ABANDON
    child). Best-effort: dispatch trouble is logged, never masks the original
    failure. Nested children skip it — the parent owns the run's lifecycle."""
    if inp.nested or not error_flow_id:
        return
    try:
        start = await workflow.execute_activity_method(
            PipelineActivities.create_error_run,
            ErrorRunInput(
                run=inp,
                error_flow_id=error_flow_id,
                failed_node_id=failed_node_id,
                message=message or "",
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
    except ActivityError:
        workflow.logger.warning("error-workflow dispatch failed", exc_info=True)
        return
    if start is None:  # unpublished/non-pipeline handler, budget, or cascade guard
        return
    with contextlib.suppress(WorkflowAlreadyStartedError):
        await workflow.start_child_workflow(
            PipelineWorkflow.run,
            RunInput(
                run_id=start.run_id,
                flow_id=error_flow_id,
                flow_version=start.flow_version,
                workspace_id=inp.workspace_id,
            ),
            id=f"run-{start.run_id}",
            task_queue=start.task_queue,
            parent_close_policy=workflow.ParentClosePolicy.ABANDON,
        )


def _retry_policy_for(node: PlanNode) -> RetryPolicy:
    """`retry_on_fail` maps to the activity RetryPolicy — up to
    `max_retries` (≤ 5) retries, exponential backoff base 2 s."""
    if not node.retry_on_fail:
        return RetryPolicy(maximum_attempts=1)
    return RetryPolicy(
        initial_interval=timedelta(seconds=2),
        backoff_coefficient=2.0,
        maximum_attempts=node.max_retries + 1,
    )


# A node-step activity paused on a breakpoint must not be timed out or
# retried out from under the debugger. In dev mode the workflow gives it an hour
# and a single attempt; prod is unchanged. Pure functions of (node, dev_mode) —
# deterministic, so scheduling replays identically (dev_mode defaults False on
# replayed histories, i.e. the prod path).
_DEV_NODE_TIMEOUT = timedelta(hours=1)


def _node_step_timeout(node: PlanNode, dev_mode: bool) -> timedelta:
    return _DEV_NODE_TIMEOUT if dev_mode else timedelta(seconds=node.timeout_s or 120)


def _node_step_heartbeat(dev_mode: bool) -> timedelta | None:
    return None if dev_mode else timedelta(seconds=30)


def _node_step_retry(node: PlanNode, dev_mode: bool) -> RetryPolicy:
    return RetryPolicy(maximum_attempts=1) if dev_mode else _retry_policy_for(node)


def _redispatch_retry(node: PlanNode, dev_mode: bool, *, used: int) -> RetryPolicy:
    """The policy for a step the workflow dispatches again
    after its resumed half failed — the same shape as the node's own, holding
    only the attempts `used` has not spent."""
    budget = _node_step_retry(node, dev_mode)
    return RetryPolicy(
        initial_interval=budget.initial_interval,
        backoff_coefficient=budget.backoff_coefficient,
        maximum_attempts=max(1, budget.maximum_attempts - used),
    )


# Failures of a resumed half that another attempt of the whole step cannot fix:
# the author's own configuration (the activity marks these by exception name,
# the same way `_error_code` reads them) and a wait that ran out.
_NOT_REDISPATCHED = frozenset(
    {"NodeConfigurationError", "ExpressionError", "workflow.wait_timeout"}
)


def _redispatchable(error: ActivityError) -> bool:
    cause = error.cause
    return not (isinstance(cause, ApplicationError) and cause.type in _NOT_REDISPATCHED)


def _redispatch_backoff(attempt: int) -> timedelta:
    """The pause before attempt `attempt + 1`, as `_retry_policy_for` would
    have paused between those two activity attempts (2 s, doubling)."""
    return timedelta(seconds=2 * 2 ** (attempt - 1))


def _error_code(error: ActivityError) -> str:
    """Surface the EXPR_ERROR code; other causes keep their type name."""
    cause = error.cause
    if isinstance(cause, ApplicationError) and cause.type:
        return "EXPR_ERROR" if cause.type == "ExpressionError" else cause.type
    return "NODE_ERROR"


def _step_findings(error: BaseException) -> list[dict[str, Any]] | None:
    """The failed step's findings, found down the cause chain the way
    `_run_error` finds its `RunError`."""
    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        found = findings_of(cause)
        if found is not None:
            return found
        cause = getattr(cause, "cause", None) or cause.__cause__
    return None


def _child_run_error(message: str | None) -> RunError:
    """A classified record for a child outcome that carries only prose.

    Every child that reached an activity has its `RunOutput.run_error` set by
    the boundary; this covers the ones that never did — the nesting-depth
    guard, a staged-input contract violation, a loop that ran out of passes.
    All of those are authoring defects, so they keep their sentence.
    """
    return RunError.of("workflow.invalid_definition", message or "the run failed")


def _elapsed_ms(started_at: datetime) -> int:
    """How long a loop pass took, in milliseconds.

    Both ends come from `workflow.now()`, which is deterministic under replay —
    the wall clock is not, and a duration that changed on every replay would
    make the `status` port's own output non-deterministic."""
    return max(0, int((workflow.now() - started_at).total_seconds() * 1000))


def _child_error_message(error: BaseException) -> str:
    """The innermost sentence a failed child workflow carries.

    A `ChildWorkflowError`'s immediate cause is only the wrapper the child
    re-raised — "Activity task failed" — and the message an author needs is a
    level or two further in. Worth unwrapping for a loop specifically: a
    skipped pass's reason is written onto the `failed` port and read by a
    person, where a sub-workflow's failure is usually read in a stack trace."""
    message = str(error)
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, ApplicationError) and cause.message:
            message = str(cause.message)
        cause = getattr(cause, "cause", None)
    return message


@workflow.defn
class CallbackDeliveryWorkflow:
    """One outbound callback: run `emit_output` under the
     retry policy, then end. Started, and abandoned, by the run it
    reports on, with the delivery id as its workflow id.

    A receiver that is still failing after five attempts is the customer's
    to fix, not an operator signal, so the workflow completes with a warning
    rather than failing (the line between their fault and ours)."""

    @workflow.run
    async def run(self, inp: EmitOutputInput) -> None:
        try:
            await workflow.execute_activity_method(
                PipelineActivities.emit_output,
                inp,
                start_to_close_timeout=_EMIT_TIMEOUT,
                retry_policy=_EMIT_RETRY,
            )
        except ActivityError:
            workflow.logger.warning("callback %s not delivered", inp.idempotency_key, exc_info=True)


@workflow.defn
class PipelineWorkflow:
    def __init__(self) -> None:
        # Phase 4 approval gate: the same inbox and the same signal name a
        # parked `CrewWorkflow` uses. One vocabulary for "a person
        # answered", so the cross-run approval inbox (post-v1) sits on one
        # mechanism instead of two.
        self._inbox: list[HumanMessage] = []
        # Has this workflow already driven the run row to a terminal
        # status? The outer catch-all uses it so a path that failed *after*
        # finalizing does not finalize twice.
        self._finalized = False
        # From the plan. False until it loads, so a run that
        # fails before it has a plan delivers nothing.
        self._callbacks = False
        # Token_id -> event_ref for every `resume_step` received. Kept
        # even for a token this workflow is not waiting on yet — a callback can
        # beat the activity that prepared it — and dropped with the workflow.
        self._resumed: dict[str, str] = {}

    @workflow.signal
    def human_input(self, msg: HumanMessage) -> None:
        self._inbox.append(msg)

    @workflow.signal
    def resume_step(self, signal: ResumeSignal) -> None:
        """The resume route spent a token and stored its callback.
        Idempotent by `token_id`, which is what lets the route re-send after a
        lost acknowledgement (review)."""
        self._resumed.setdefault(signal.token_id, signal.event_ref)

    async def _finalize(self, fin: FinalizeRunInput) -> RunOutput:
        """The single terminal-bookkeeping call site. Every path that
        ends this run goes through here, so `_finalized` is always true when
        the run row has been written."""
        if (
            fin.status != "succeeded"
            and not fin.run.nested
            and workflow.patched(_RELEASE_CLAIMS_PATCH)
        ):
            # Before the terminal write, so the sheet says "TODO" again by the
            # time anyone reads that the run failed. Never in its way, though:
            # the activity swallows a source's failure itself, and this guards
            # against the activity not running at all.
            with contextlib.suppress(ActivityError):
                await workflow.execute_activity_method(
                    PipelineActivities.release_record_claims,
                    fin,
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
        output = await workflow.execute_activity_method(
            PipelineActivities.finalize_run,
            fin,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        self._finalized = True
        await self._emit(fin.run, "run.completed", key=f"{fin.run.run_id}:completed")
        return output

    async def _emit(self, inp: RunInput, event: CallbackEvent, *, key: str) -> None:
        """Start the callback for one edge of this run, then
        move on. Delivery is its own workflow, abandoned on close, so a slow
        or dead receiver holds up neither this run nor anything awaiting its
        result (an MCP tool call, a parent run). `key` is the delivery id the
        receiver dedups on, and the child's workflow id, so a replayed start
        collapses to the one already running."""
        if not self._callbacks or inp.nested or not workflow.patched(_CALLBACKS_PATCH):
            return
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await workflow.start_child_workflow(
                CallbackDeliveryWorkflow.run,
                EmitOutputInput(run=inp, output_ref=None, idempotency_key=key, event=event),
                id=f"callback-{key}",
                parent_close_policy=workflow.ParentClosePolicy.ABANDON,
            )

    @workflow.run
    async def run(self, inp: RunInput) -> RunOutput:
        """Outer catch-all: no fault leaves this workflow with the run row
        non-terminal.

        The per-node handling inside `_execute` covers the node-step failures
        the on_error matrix describes; this covers everything between them —
        `load_execution_plan`, the housekeeping activities, finalize itself.
        Without it a plan-load failure left the run `queued`/`running` forever
        with nothing in the workspace to explain why.
        """
        try:
            return await self._execute(inp)
        except Exception as error:
            # A user cancel (`POST /runs/{id}/cancel`) arrives bare or, landing
            # while an activity is in flight (the approval park, a running step),
            # as its `ActivityError(cause=CancelledError)` — once finalized
            # `failed`. Either way the run row ends `cancelled`.
            if not is_cancelled_exception(error):
                return await self._fail_terminally(inp, error)
            await self._finalize_cancelled(inp)
            raise  # Temporal's own control flow, never a tenant fault
        except asyncio.CancelledError:
            await self._finalize_cancelled(inp)
            raise

    async def _finalize_cancelled(self, inp: RunInput) -> None:
        """Shielded, so finalize runs once cancellation is delivered. A nested
        child shares its parent's run row; the parent's own cancel finalizes it."""
        if not inp.nested and not self._finalized:
            await asyncio.shield(self._finalize(FinalizeRunInput(run=inp, status="cancelled")))

    async def _fail_terminally(self, inp: RunInput, error: Exception) -> RunOutput:
        """Drive the run to `failed`, then decide whether the *workflow* failed.

        A tenant's broken config is a business outcome — the workflow
        completes with a failed `RunOutput`, exactly as the nested-child path
        already does. Only our faults fail the workflow, so "workflow failed"
        in the Temporal namespace is a pure operator signal.
        """
        err = _run_error(error)
        if not self._finalized:
            await self._finalize_failed_best_effort(inp, err)
        if _is_tenant_fault(err):
            return RunOutput(
                run_id=inp.run_id,
                status="failed",
                error=err.message,
                failed_node_id=err.node_id,
                run_error=err,
            )
        raise error

    async def _finalize_failed_best_effort(self, inp: RunInput, err: RunError) -> None:
        """Last line of defense. If finalize is itself what failed (the DB is
        down), log and let the housekeeping sweep reconcile the run —
        raising here would only replace one lost run with two."""
        try:
            await self._finalize(
                FinalizeRunInput(run=inp, status="failed", failed_node_id=err.node_id, error=err)
            )
        except Exception:
            workflow.logger.warning(
                "could not finalize run %s as failed (ref=%s)", inp.run_id, err.ref, exc_info=True
            )

    async def _execute(self, inp: RunInput) -> RunOutput:  # noqa: C901, PLR0912, PLR0915
        plan = await workflow.execute_activity_method(
            PipelineActivities.load_execution_plan,
            inp,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_TRANSIENT_RETRY,  # a plan load is a DB read
        )
        self._callbacks = plan.callbacks
        # Pinned upstream outputs arrive pre-completed: their docs are
        # already persisted, so downstream nodes read them like any other.
        results: dict[str, StepResult] = {result.step_id: result for result in plan.precompleted}
        # `$vars`: the run's variables live here, in workflow state,
        # which Temporal already persists and replays. No table, no I/O, and no
        # locking — `run` is a sequential `for` with an await per node,
        # so there is no concurrent write to race with.
        variables: dict[str, Any] = dict(plan.variable_defaults)
        for node in plan.nodes:  # explicit, stored order — deterministic
            if not plan.should_run(node.id, results):
                continue  # branch pruning from If/Switch port routing
            if node.role == "wait" and not node.wait_webhook:
                if node.wait_until:
                    # `workflow.now()` is replay-safe, so the delay is measured
                    # from when the Wait is *reached* — not from run start — and
                    # a moment already past simply does not sleep.
                    target = datetime.fromisoformat(node.wait_until)
                    delay = (target - workflow.now()).total_seconds()
                    if delay > 0:
                        await workflow.sleep(delay)  # durable timer
                elif node.wait_seconds > 0:
                    await workflow.sleep(node.wait_seconds)  # durable timer
                # Wait passes items through; downstream input loading resolves
                # its edges transitively (activities), so it "emits" on main.
                results[node.id] = StepResult(
                    step_id=node.id, status="succeeded", emitted_ports=["main"]
                )
                continue
            if node.role == "approval":  # Human gate in a pipeline
                try:
                    results[node.id] = await self._run_approval(inp, node, variables)
                except ActivityError as error:
                    if is_cancelled_exception(error):
                        raise  # a cancel during the park, not a failed gate: `run` finalizes it
                    # Deliberately *not* the on_error matrix. A gate's ports are
                    # `approved`/`rejected` — there is no `main` or `error` port
                    # for a continue/error_output item to land on, so honouring
                    # the matrix would write items nothing downstream can read
                    # and lose the branch in silence. The only failures here are
                    # authoring defects (an unreadable message, a gate buried in
                    # a sub-flow), and stopping is the honest answer to those.
                    await self._finalize(
                        FinalizeRunInput(
                            run=inp,
                            status="failed",
                            failed_node_id=node.id,
                            error=_run_error(error),
                        )
                    )
                    await _start_error_flow(
                        inp,
                        plan.error_flow_id,
                        failed_node_id=node.id,
                        message=_error_message(error),
                    )
                    raise
                if results[node.id].budget_exceeded:
                    return await self._finalize_budget_cancel(inp)
                continue
            if node.role == "crew":  # crew-as-node child workflow
                child = await self._run_crew_child(inp, plan, node)
                if child.status == "cancelled" and child.error == "budget_exceeded":
                    return await self._finalize_budget_cancel(inp)
                if child.status == "failed":
                    if node.on_error == "stop":
                        await self._finalize(
                            FinalizeRunInput(
                                run=inp,
                                status="failed",
                                failed_node_id=node.id,
                                error=child.run_error or _child_run_error(child.error),
                            )
                        )
                        await _start_error_flow(
                            inp,
                            plan.error_flow_id,
                            failed_node_id=node.id,
                            message=child.error,
                        )
                        raise ApplicationError(child.error or "crew node failed")
                    results[node.id] = await workflow.execute_activity_method(
                        PipelineActivities.persist_error_output,
                        PersistErrorOutputInput(
                            run=inp,
                            node_id=node.id,
                            port="main" if node.on_error == "continue" else "error",
                            code="CREW_ERROR",
                            message=child.error or "crew node failed",
                        ),
                        start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                        retry_policy=_HOUSEKEEPING_RETRY,
                    )
                    continue
                results[node.id] = await workflow.execute_activity_method(
                    PipelineActivities.persist_crew_node_output,
                    PersistCrewNodeOutputInput(
                        run=inp,
                        node_id=node.id,
                        answer=child.answer or "",
                        binary=child.binary,
                        structured=child.structured,
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
                if results[node.id].budget_exceeded:
                    return await self._finalize_budget_cancel(inp)
                continue
            if node.role == "subflow":  # Execute Sub-workflow child
                child = await self._run_subflow_child(inp, plan, node)
                if child.status == "cancelled" and child.error == "budget_exceeded":
                    return await self._finalize_budget_cancel(inp)
                if child.status == "failed":
                    if node.on_error == "stop":
                        await self._finalize(
                            FinalizeRunInput(
                                run=inp,
                                status="failed",
                                failed_node_id=node.id,
                                error=child.run_error or _child_run_error(child.error),
                            )
                        )
                        await _start_error_flow(
                            inp,
                            plan.error_flow_id,
                            failed_node_id=node.id,
                            message=child.error,
                        )
                        raise ApplicationError(child.error or "sub-workflow node failed")
                    results[node.id] = await workflow.execute_activity_method(
                        PipelineActivities.persist_error_output,
                        PersistErrorOutputInput(
                            run=inp,
                            node_id=node.id,
                            port="main" if node.on_error == "continue" else "error",
                            code="SUBFLOW_ERROR",
                            message=child.error or "sub-workflow node failed",
                        ),
                        start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                        retry_policy=_HOUSEKEEPING_RETRY,
                    )
                    continue
                results[node.id] = await workflow.execute_activity_method(
                    PipelineActivities.persist_subflow_node_output,
                    PersistSubflowNodeOutputInput(
                        run=inp,
                        node_id=node.id,
                        flow_id=node.subflow_flow_id or "",
                        flow_version=node.subflow_flow_version or 0,
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
                if results[node.id].budget_exceeded:
                    return await self._finalize_budget_cancel(inp)
                continue
            if node.role == "loop":  # Loop: the body flow, pass after pass
                outcome = await self._run_loop(inp, plan, node, variables)
                if isinstance(outcome, StepResult):
                    results[node.id] = outcome
                    if outcome.budget_exceeded:
                        return await self._finalize_budget_cancel(inp)
                    continue
                if outcome.status == "cancelled" and outcome.error == "budget_exceeded":
                    return await self._finalize_budget_cancel(inp)
                if node.on_error == "stop":
                    await self._finalize(
                        FinalizeRunInput(
                            run=inp,
                            status="failed",
                            failed_node_id=node.id,
                            error=outcome.run_error or _child_run_error(outcome.error),
                        )
                    )
                    await _start_error_flow(
                        inp,
                        plan.error_flow_id,
                        failed_node_id=node.id,
                        message=outcome.error,
                    )
                    raise ApplicationError(outcome.error or "loop node failed")
                results[node.id] = await workflow.execute_activity_method(
                    PipelineActivities.persist_error_output,
                    PersistErrorOutputInput(
                        run=inp,
                        node_id=node.id,
                        port="main" if node.on_error == "continue" else "error",
                        code="LOOP_ERROR",
                        message=outcome.error or "loop node failed",
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
                continue
            step_activity = (
                PipelineActivities.run_agent_step
                if node.role == "agent"
                else PipelineActivities.run_node
            )
            try:
                if node.role == "wait":
                    # "until a webhook is called" — the only Wait that
                    # reaches here. It can fail (a timeout set to fail), so it
                    # takes the ordinary step path and its on_error handling.
                    results[node.id] = await self._run_webhook_wait(
                        inp, plan, node, dict(variables)
                    )
                else:
                    results[node.id] = await self._run_step(
                        inp, plan, node, step_activity, dict(variables)
                    )
            except ActivityError as error:
                if is_cancelled_exception(error):
                    raise  # a cancel mid-step, not a failed step: `run` finalizes it
                if node.on_error == "stop":
                    await self._finalize(
                        FinalizeRunInput(
                            run=inp,
                            status="failed",
                            failed_node_id=node.id,
                            error=_run_error(error),
                        )
                    )
                    await _start_error_flow(
                        inp,
                        plan.error_flow_id,
                        failed_node_id=node.id,
                        message=_error_message(error),
                    )
                    raise
                # continue -> error item on "main"; error_output -> "error" port
                results[node.id] = await workflow.execute_activity_method(
                    PipelineActivities.persist_error_output,
                    PersistErrorOutputInput(
                        run=inp,
                        node_id=node.id,
                        port="main" if node.on_error == "continue" else "error",
                        code=_error_code(error),
                        message=_error_message(error),
                        findings=_step_findings(error),
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
            else:
                # `$vars`: a step's writes land only when it
                # succeeded — the failure paths above jump straight past this,
                # so a node that raised leaves no half-written state behind.
                variables.update(results[node.id].variable_updates)
                if node.role == "agent" and results[node.id].output_ref:
                    # Async guardrail tier: judge the agent step's
                    # output off the hot path, after it already persisted and
                    # streamed. Best-effort — a no-op unless a gateway and
                    # async detectors are wired.
                    await _run_async_guardrails(
                        AsyncGuardrailInput(
                            run=inp,
                            step_id=node.id,
                            output_ref=results[node.id].output_ref,
                        )
                    )
            if results[node.id].budget_exceeded:
                # Kill-switch: the step's ledger write tipped the
                # workspace budget — cancel at this step boundary instead of
                # dispatching any further activity.
                return await self._finalize_budget_cancel(inp)
        return await self._finalize(FinalizeRunInput(run=inp, status="succeeded"))

    async def _run_step(
        self,
        inp: RunInput,
        plan: WorkflowPlan,
        node: PlanNode,
        step_activity: Any,
        variables: dict[str, Any],
    ) -> StepResult:
        """One node step, and — only when it suspends — its wait.
        The first dispatch is scheduled exactly as it always was, so
        a history with no suspended step replays unchanged; everything after
        is reached only through `status == "suspended"`, which no earlier
        history contains, so no `workflow.patched` marker is needed.

        A resumed half that reports a failure is retried the explicit way:
        the step is dispatched again as the next attempt, after the
        node's own backoff, with a fresh token. A wait that ran out is not
        retried — the author's `max_wait` is the deadline."""
        result: StepResult = await workflow.execute_activity_method(
            step_activity,
            NodeStepInput(run=inp, node_id=node.id, variables=variables),
            start_to_close_timeout=_node_step_timeout(node, plan.dev_mode),
            heartbeat_timeout=_node_step_heartbeat(plan.dev_mode),
            retry_policy=_node_step_retry(node, plan.dev_mode),
        )
        budget = _node_step_retry(node, plan.dev_mode).maximum_attempts
        while result.status == "suspended":
            info = result.suspension
            if info is None:
                raise ApplicationError(
                    "a suspended step reported no suspension", non_retryable=True
                )
            try:
                return await self._await_suspended(inp, plan, node, info, variables)
            except ActivityError as error:
                if info.attempt >= budget or not _redispatchable(error):
                    raise
            await workflow.sleep(_redispatch_backoff(info.attempt))
            result = await workflow.execute_activity_method(
                step_activity,
                NodeStepInput(
                    run=inp, node_id=node.id, variables=variables, attempt_base=info.attempt
                ),
                start_to_close_timeout=_node_step_timeout(node, plan.dev_mode),
                heartbeat_timeout=_node_step_heartbeat(plan.dev_mode),
                retry_policy=_redispatch_retry(node, plan.dev_mode, used=info.attempt),
            )
        return result

    async def _run_webhook_wait(
        self, inp: RunInput, plan: WorkflowPlan, node: PlanNode, variables: dict[str, Any]
    ) -> StepResult:
        """A Wait "until a webhook is called". The token is
        found or minted by a housekeeping activity — an earlier step's
        `$execution.resume_url` may already have minted it — and then the Wait
        waits exactly as a suspended step does. A timeout fails the step or,
        with `on_timeout: continue`, lets the items through."""
        info: SuspensionInfo = await workflow.execute_activity_method(
            PipelineActivities.prepare_wait_resume,
            PrepareWaitInput(run=inp, node_id=node.id, variables=variables),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        return await self._await_suspended(
            inp,
            plan,
            node,
            info,
            variables,
            wait=True,
            release_on_timeout=node.wait_on_timeout == "continue",
        )

    async def _await_suspended(
        self,
        inp: RunInput,
        plan: WorkflowPlan,
        node: PlanNode,
        info: SuspensionInfo,
        variables: dict[str, Any],
        *,
        wait: bool = False,
        release_on_timeout: bool = False,
    ) -> StepResult:
        """Wait for the callback, or poll, until `deadline`.
        `wait` marks a webhook Wait node, whose callback is finished by
        `finish_wait` (no node method) instead of `finish_node`; with
        `release_on_timeout` its timeout lets the items through instead of
        failing the step.
        The wait itself holds no activity and no worker slot. A cancel revokes
        the token on the way out; a timeout fails the step through
        `settle_waiting_step`, which raises it typed, so the caller's on_error
        handling treats it like any failed step."""

        def settle(reason: Literal["timeout", "cancelled", "released"]) -> WaitingStepInput:
            return WaitingStepInput(
                run=inp,
                node_id=node.id,
                reason=reason,
                kind=info.kind,
                token_id=info.token_id,
                wait_s=info.max_wait_s,
                variables=variables,
                attempt=info.attempt,
            )

        async def settle_waiting(reason: Literal["timeout", "cancelled", "released"]) -> None:
            await workflow.execute_activity_method(
                PipelineActivities.settle_waiting_step,
                settle(reason),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )

        def resumed_half(**fields: Any) -> ResumeStepInput:
            return ResumeStepInput(
                run=inp, node_id=node.id, variables=variables, attempt=info.attempt, **fields
            )

        try:
            if info.kind == "callback":
                token_id = info.token_id or ""
                if token_id not in self._resumed:
                    remaining = (info.deadline - workflow.now()).total_seconds()
                    try:
                        if remaining <= 0:
                            raise TimeoutError
                        await workflow.wait_condition(
                            lambda: token_id in self._resumed,
                            timeout=timedelta(seconds=remaining),
                        )
                    except TimeoutError:
                        if release_on_timeout:
                            await settle_waiting("released")
                            return StepResult(
                                step_id=node.id, status="succeeded", emitted_ports=["main"]
                            )
                        await settle_waiting("timeout")  # raises the step's failure
                        raise
                return await workflow.execute_activity_method(
                    PipelineActivities.finish_wait if wait else PipelineActivities.finish_node,
                    resumed_half(
                        kind="callback", token_id=token_id, event_ref=self._resumed[token_id]
                    ),
                    start_to_close_timeout=_node_step_timeout(node, plan.dev_mode),
                    heartbeat_timeout=_node_step_heartbeat(plan.dev_mode),
                    retry_policy=_TRANSIENT_RETRY,
                )
            interval = info.first_after_s
            while True:
                remaining = (info.deadline - workflow.now()).total_seconds()
                if remaining <= 0:
                    await settle_waiting("timeout")  # raises the step's failure
                await workflow.sleep(min(interval, remaining))
                tick: StepResult = await workflow.execute_activity_method(
                    PipelineActivities.poll_node,
                    resumed_half(kind="poll", deadline=info.deadline),
                    start_to_close_timeout=_node_step_timeout(node, plan.dev_mode),
                    heartbeat_timeout=_node_step_heartbeat(plan.dev_mode),
                    retry_policy=_TRANSIENT_RETRY,
                )
                if tick.status != "suspended":
                    return tick
                interval = next_poll_interval(
                    interval,
                    max_wait_s=info.max_wait_s,
                    retry_after_s=tick.suspension.retry_after_s if tick.suspension else None,
                )
        except (asyncio.CancelledError, CancelledError):
            await asyncio.shield(settle_waiting("cancelled"))
            raise

    async def _finalize_budget_cancel(self, inp: RunInput) -> RunOutput:
        """Kill-switch: cancel the run at a boundary. For a nested
        pipeline `finalize_run` records nothing (the parent owns the run row)
        but still returns `cancelled`, so the calling crew propagates up."""
        return await self._finalize(
            FinalizeRunInput(run=inp, status="cancelled", cancel_reason="budget_exceeded")
        )

    async def _run_crew_child(self, inp: RunInput, plan: WorkflowPlan, node: PlanNode) -> RunOutput:
        """Crew-as-node: run the referenced crew as a child workflow
        that shares this run's row (prefixed steps, synthetic thread). A
        child failure comes back as a `failed` RunOutput so the node's
        on_error matrix applies uniformly; the depth guard refuses runaway
        recursion before spinning a child up."""
        if inp.step_prefix.count(".") >= MAX_NESTING_DEPTH:
            return RunOutput(
                run_id=inp.run_id,
                status="failed",
                error=f"max nesting depth {MAX_NESTING_DEPTH} exceeded at crew node {node.id!r}",
            )
        prefix = f"{inp.step_prefix}{node.id}."
        # Hand over the data, not just control. Without this the crew opens on
        # an empty conversation and has to invent its own input — see
        # `stage_crew_input`. Mirrors the `stage_subflow_input` call below.
        try:
            stage = await workflow.execute_activity_method(
                PipelineActivities.stage_crew_input,
                StageCrewInput(run=inp, node_id=node.id),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError as error:
            return _failed_unless_cancelled(inp.run_id, error, _error_message(error))
        # Trigger data reaches the crew as its opening message, so a run
        # that came in on an external channel gates its agents' side-effecting
        # tools. An older history recorded no result here (None).
        untrusted = (
            workflow.patched(_CREW_NODE_TRUST_PATCH)
            and stage is not None
            and stage.untrusted_channel
        )
        # Here, not at the top: `crew` imports this module (pipeline-as-tool).
        from tamtree_engine.workflows.crew import CrewWorkflow

        try:
            return await workflow.execute_child_workflow(
                CrewWorkflow.run,
                CrewRunInput(
                    run_id=inp.run_id,
                    flow_id=node.crew_flow_id or "",
                    flow_version=node.crew_flow_version or 0,
                    workspace_id=inp.workspace_id,
                    step_prefix=prefix,
                    simulate=inp.simulate,  # The whole run tree simulates
                    # Synthetic thread: a stable, run-scoped conversation id so
                    # the nested crew's checkpoints never touch a real thread.
                    conversation_id=f"{inp.run_id}:{prefix}",
                    max_cost_usd=node.crew_max_cost_usd,  # The step's cap wins
                    output_schema=node.crew_output_schema,  # So does its shape
                    untrusted_channel=untrusted,
                ),
                id=f"run-{inp.run_id}-{prefix}",
                task_queue=node.crew_task_queue or plan.task_queue,
            )
        except ChildWorkflowError as error:
            return _failed_unless_cancelled(inp.run_id, error, str(error.cause or error))

    async def _run_subflow_child(
        self, inp: RunInput, plan: WorkflowPlan, node: PlanNode
    ) -> RunOutput:
        """Execute Sub-workflow: stage the input contract, then run the
        referenced pipeline as a child workflow that shares this run's row
        (prefixed steps, rules). Contract violations and child failures
        come back as a `failed` RunOutput so the node's on_error matrix
        applies uniformly; the depth guard refuses runaway recursion."""
        if inp.step_prefix.count(".") >= MAX_NESTING_DEPTH:
            return RunOutput(
                run_id=inp.run_id,
                status="failed",
                error=(
                    f"max nesting depth {MAX_NESTING_DEPTH} exceeded at sub-workflow"
                    f" node {node.id!r}"
                ),
            )
        try:
            stage = await workflow.execute_activity_method(
                PipelineActivities.stage_subflow_input,
                StageSubflowInput(
                    run=inp,
                    node_id=node.id,
                    flow_id=node.subflow_flow_id or "",
                    flow_version=node.subflow_flow_version or 0,
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError as error:
            return _failed_unless_cancelled(inp.run_id, error, _error_message(error))
        if stage.error is not None:
            return RunOutput(run_id=inp.run_id, status="failed", error=stage.error)
        prefix = f"{inp.step_prefix}{node.id}."
        try:
            return await workflow.execute_child_workflow(
                PipelineWorkflow.run,
                RunInput(
                    run_id=inp.run_id,
                    flow_id=node.subflow_flow_id or "",
                    flow_version=node.subflow_flow_version or 0,
                    workspace_id=inp.workspace_id,
                    step_prefix=prefix,
                    simulate=inp.simulate,  # The whole run tree simulates
                ),
                id=f"run-{inp.run_id}-{prefix}",
                task_queue=node.subflow_task_queue or plan.task_queue,
            )
        except ChildWorkflowError as error:
            # The innermost reason, not the "Activity task failed" wrapper.
            return _failed_unless_cancelled(inp.run_id, error, _child_error_message(error))

    async def _run_approval(
        self, inp: RunInput, node: PlanNode, variables: dict[str, Any]
    ) -> StepResult:
        """In a pipeline: park the run until a person decides.

        `wait_condition` is the whole mechanism — zero compute while parked, no
        polling, no timer to reconcile, and a history that stays bounded because
        a pipeline parks at most once per approval node (which is why this
        copies `CrewWorkflow`'s inbox and *not* its Continue-As-New machinery).

        Silence rejects unless the author deliberately said otherwise: the
        rule is that an approval gate is never auto-approved. Anything that is
        not `approve` — a reject, an edit, a stray reply typed into the wrong
        surface — is a reject, because a gate that treats an ambiguous answer as
        consent is not a gate."""
        park = await workflow.execute_activity_method(
            PipelineActivities.park_for_approval,
            ParkForApprovalInput(
                run=inp,
                node_id=node.id,
                workflow_id=workflow.info().workflow_id,
                variables=dict(variables),
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        # Tell the app a person is needed, so it can notify one
        # without polling. After the park, so the gate is readable when it asks.
        await self._emit(
            inp, "run.awaiting_human", key=f"{inp.run_id}:awaiting_human:{inp.step_prefix}{node.id}"
        )
        timed_out = False
        try:
            await workflow.wait_condition(
                lambda: bool(self._inbox),
                # 0 ⇒ wait forever: a gate on a run nobody is watching should
                # not quietly decide for itself just because a day went by.
                timeout=(
                    timedelta(seconds=node.approval_timeout_s)
                    if node.approval_timeout_s > 0
                    else None
                ),
            )
        except TimeoutError:
            timed_out = True
        # A cancel while parked propagates to `run`, which finalizes it `cancelled`.
        if timed_out:
            decision = node.approval_on_timeout
            message = "Nobody answered before the deadline."
            decided_by = ""
        else:
            answer = self._inbox.pop(0)
            decision = "approve" if answer.decision == "approve" else "reject"
            message = answer.content
            decided_by = answer.decided_by
        return await workflow.execute_activity_method(
            PipelineActivities.resume_from_approval,
            ResumeFromApprovalInput(
                run=inp,
                node_id=node.id,
                decision=decision,
                message=message,
                decided_by=decided_by,
                title=park.title,
                timed_out=timed_out,
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )

    async def _run_loop(  # noqa: C901
        self, inp: RunInput, plan: WorkflowPlan, node: PlanNode, variables: dict[str, Any]
    ) -> StepResult | RunOutput:
        """Loop: run the body flow pass after pass.

        The iteration lives here, in workflow code, so the graph stays acyclic
        and Temporal replays the repetition deterministically — no loop-back
        edge ever exists for `compute_execution_order` or branch pruning to
        trip over. Each pass is an ordinary child `PipelineWorkflow` sharing
        this run's row, namespaced `{node}:{k}.`; the colon keeps a
        500-pass loop at exactly one nesting level, because the depth guard
        counts dots.

        `for_each` walks batches of this node's input items until they run out;
        `while` feeds each pass's output back in and asks an activity, after
        every pass, whether to go round again (do-while, and the
        condition cannot be resolved in workflow code). Returns the loop's own
        `StepResult`, or a `RunOutput` carrying the failure for the caller's
        on_error matrix — the same shape `_run_subflow_child` uses, so a loop
        fails through exactly the paths a sub-workflow does."""
        if inp.step_prefix.count(".") >= MAX_NESTING_DEPTH:
            return RunOutput(
                run_id=inp.run_id,
                status="failed",
                error=f"max nesting depth {MAX_NESTING_DEPTH} exceeded at loop node {node.id!r}",
            )
        failures: list[LoopFailure] = []
        # One per pass, whatever became of it — the `status` port's source.
        passes: list[LoopPassRecord] = []
        iteration = 0
        capped = True  # cleared by every exit that is not "ran out of passes"
        while iteration < node.loop_max_iterations:
            try:
                stage = await workflow.execute_activity_method(
                    PipelineActivities.stage_loop_iteration,
                    StageLoopIterationInput(
                        run=inp,
                        node_id=node.id,
                        flow_id=node.loop_flow_id or "",
                        flow_version=node.loop_flow_version or 0,
                        iteration=iteration,
                        mode=node.loop_mode,
                        batch_size=node.loop_batch_size,
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
            except ActivityError as error:
                return _failed_unless_cancelled(inp.run_id, error, _error_message(error))
            if stage.error is not None:
                if (
                    stage.contract_violation
                    and node.loop_mode == "for_each"
                    and node.loop_on_item_error == "skip"
                ):
                    # Bad data, not a broken flow: an author who asked for
                    # failing items to be skipped meant this too. Before, one
                    # row that missed the body's input schema ended the whole
                    # run — the `skip` they chose never got a say.
                    failures.append(LoopFailure(iteration=iteration, error=stage.error))
                    passes.append(
                        LoopPassRecord(iteration=iteration, status="failed", error=stage.error)
                    )
                    iteration += 1
                    continue
                return RunOutput(run_id=inp.run_id, status="failed", error=stage.error)
            if stage.exhausted:  # for_each: the input items ran out — a clean stop
                capped = False
                break
            if iteration == 0 and stage.total_items is not None:
                # Refuse a list this loop cannot finish, before it starts.
                # `for_each` used to stop at `max_iterations` and report success,
                # so a 240-item list quietly became a 25-item one. Counting up
                # front costs nothing (the staging activity had already loaded
                # the list to slice it) and turns silent truncation into a
                # refusal with nothing half-run.
                passes_needed = -(-stage.total_items // max(1, node.loop_batch_size))
                if (
                    passes_needed > node.loop_max_iterations
                    and node.loop_on_max_iterations == "fail"
                ):
                    return RunOutput(
                        run_id=inp.run_id,
                        status="failed",
                        error=(
                            f"loop node {node.id!r} was given {stage.total_items} items, which"
                            f" needs {passes_needed} passes, but only {node.loop_max_iterations}"
                            " are allowed — raise Maximum passes, increase Items per pass, or set"
                            ' "When the cap is reached" to carry on with what fits'
                        ),
                    )
            prefix = f"{inp.step_prefix}{node.id}:{iteration}."
            # `workflow.now()` rather than the wall clock: it is the replay-safe
            # one, so a re-run reports the same duration it did the first time.
            started_at = workflow.now()
            try:
                child = await workflow.execute_child_workflow(
                    PipelineWorkflow.run,
                    RunInput(
                        run_id=inp.run_id,
                        flow_id=node.loop_flow_id or "",
                        flow_version=node.loop_flow_version or 0,
                        workspace_id=inp.workspace_id,
                        step_prefix=prefix,
                        simulate=inp.simulate,  # The whole run tree simulates
                    ),
                    id=f"run-{inp.run_id}-{prefix}",
                    task_queue=node.loop_task_queue or plan.task_queue,
                )
            except ChildWorkflowError as error:
                child = _failed_unless_cancelled(inp.run_id, error, _child_error_message(error))
            if child.status == "cancelled" and child.error == "budget_exceeded":
                return child
            if child.status == "failed":
                if node.loop_mode == "for_each" and node.loop_on_item_error == "skip":
                    # Per-pass isolation: this batch bounces to the `failed`
                    # port and the loop carries on — "tolerate 3 out of 100",
                    # which the connectors' own item loops cannot express.
                    failures.append(
                        LoopFailure(iteration=iteration, error=child.error or "loop pass failed")
                    )
                    passes.append(
                        LoopPassRecord(
                            iteration=iteration,
                            status="failed",
                            error=child.error or "loop pass failed",
                            duration_ms=_elapsed_ms(started_at),
                        )
                    )
                    iteration += 1
                    continue
                # Finalize before failing: the passes that already succeeded
                # are real work, and returning here used to throw their output
                # away so that "item 50 of 100 failed" left no trace of the 49.
                # The run still fails — the operator can now see how far it got.
                passes.append(
                    LoopPassRecord(
                        iteration=iteration,
                        status="failed",
                        error=child.error or "loop pass failed",
                        duration_ms=_elapsed_ms(started_at),
                    )
                )
                await workflow.execute_activity_method(
                    PipelineActivities.finalize_loop_output,
                    FinalizeLoopOutputInput(
                        run=inp,
                        node_id=node.id,
                        mode=node.loop_mode,
                        iterations=iteration,
                        failures=failures,
                        passes=passes,
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
                return RunOutput(
                    run_id=inp.run_id, status="failed", error=child.error or "loop pass failed"
                )
            try:
                collected = await workflow.execute_activity_method(
                    PipelineActivities.collect_loop_iteration,
                    CollectLoopIterationInput(
                        run=inp,
                        node_id=node.id,
                        flow_id=node.loop_flow_id or "",
                        flow_version=node.loop_flow_version or 0,
                        iteration=iteration,
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
            except ActivityError as error:
                return _failed_unless_cancelled(inp.run_id, error, _error_message(error))
            if collected.status == "failed":
                # A body that judged its own work a failure fails its pass,
                # routed exactly as a crash is. The alternative — a green pass
                # carrying a sad message — would make `on_item_error` mean
                # "crashed" rather than "did not work", and an author who wrote
                # Return(status="failed") plainly meant the latter.
                reason = collected.message or "the sub-workflow returned a failed status"
                passes.append(
                    LoopPassRecord(
                        iteration=iteration,
                        status="failed",
                        error=reason,
                        message=collected.message,
                        duration_ms=_elapsed_ms(started_at),
                    )
                )
                if node.loop_mode == "for_each" and node.loop_on_item_error == "skip":
                    failures.append(LoopFailure(iteration=iteration, error=reason))
                    iteration += 1
                    continue
                await workflow.execute_activity_method(
                    PipelineActivities.finalize_loop_output,
                    FinalizeLoopOutputInput(
                        run=inp,
                        node_id=node.id,
                        mode=node.loop_mode,
                        iterations=iteration,
                        failures=failures,
                        passes=passes,
                    ),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
                return RunOutput(run_id=inp.run_id, status="failed", error=reason)
            passes.append(
                LoopPassRecord(
                    iteration=iteration,
                    status=collected.status or "succeeded",
                    message=collected.message,
                    duration_ms=_elapsed_ms(started_at),
                )
            )
            iteration += 1
            if node.loop_mode == "while":
                try:
                    keep_going = await workflow.execute_activity_method(
                        PipelineActivities.evaluate_loop_condition,
                        EvaluateLoopConditionInput(
                            run=inp,
                            node_id=node.id,
                            iteration=iteration - 1,
                            condition=node.loop_condition,
                            # The parent's variables are read-only in here
                            # and frozen for the whole loop — a `Set Variable` in
                            # the body writes the body's own scope, never this one.
                            variables=dict(variables),
                        ),
                        start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                        retry_policy=_HOUSEKEEPING_RETRY,
                    )
                except ActivityError as error:
                    # An unreadable condition leaves through on_error (an
                    # escape once left the run row "running" forever).
                    return _failed_unless_cancelled(inp.run_id, error, _error_message(error))
                if not keep_going:
                    capped = False
                    break
        if capped and node.loop_mode == "while" and node.loop_on_max_iterations == "fail":
            # A `while` that ran out of passes never saw its condition go
            # false, which is a defect in the flow and not something to paper
            # over. `continue` is the deliberate "at most N rounds" opt-out.
            return RunOutput(
                run_id=inp.run_id,
                status="failed",
                error=(
                    f"loop node {node.id!r} reached its maximum of {node.loop_max_iterations}"
                    " passes without its condition becoming false"
                ),
            )
        return await workflow.execute_activity_method(
            PipelineActivities.finalize_loop_output,
            FinalizeLoopOutputInput(
                run=inp,
                node_id=node.id,
                mode=node.loop_mode,
                iterations=iteration,
                failures=failures,
                passes=passes,
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )

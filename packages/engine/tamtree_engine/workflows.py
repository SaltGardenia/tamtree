"""§6.3 `PipelineWorkflow` / §6.4 `CrewWorkflow` — the normative pseudocode,
implemented exactly.

Workflow code is deterministic: it walks the stored order, branches only on
`StepResult` fields, sleeps durable timers for Wait nodes, and delegates
every side effect to the §6.5 activities. Nesting (P4.10) composes the two
primitives as child workflows sharing the parent run row: a pipeline step can
be a crew (crew-as-node) and a crew turn can call a pipeline as a tool
(pipeline-as-tool). A nested child skips terminal bookkeeping — the parent
owns the run's lifecycle — and a nested budget trip cancels the whole run at
the boundary.
"""

import asyncio
import contextlib
from datetime import datetime, timedelta
from typing import Any, Literal

from temporalio import workflow
from temporalio.common import Priority, RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    CancelledError,
    ChildWorkflowError,
    WorkflowAlreadyStartedError,
    is_cancelled_exception,
)

# Aliased, never imported under its own name. `temporalio.exceptions.TimeoutError`
# is **not** a subclass of the builtin — it descends from `FailureError` — and the
# two `except TimeoutError:` clauses below are catching the *builtin* one that
# `workflow.wait_condition(timeout=...)` raises. Importing it plainly would
# silently rebind those clauses to a class they can never see.
from temporalio.exceptions import TimeoutError as ActivityTimeoutError

with workflow.unsafe.imports_passed_through():
    from tamtree_kernel.errors import ErrorCategory, RunError
    from tamtree_plugin_sdk.items import BinaryRef

    from tamtree_engine.activities.app_builds import AppBuildActivities
    from tamtree_engine.activities.boundary import findings_of, run_error_of
    from tamtree_engine.activities.codepackages import CodePackageActivities
    from tamtree_engine.activities.composer import ComposerActivities
    from tamtree_engine.activities.conversations import ConversationQueueActivities
    from tamtree_engine.activities.crew import CrewActivities
    from tamtree_engine.activities.digest import DigestActivities
    from tamtree_engine.activities.evals import EvalActivities
    from tamtree_engine.activities.guardrails import GuardrailActivities
    from tamtree_engine.activities.knowledge import KbIngestActivities
    from tamtree_engine.activities.pipeline import PipelineActivities
    from tamtree_engine.activities.promotions import PromotionActivities
    from tamtree_engine.activities.runtimes import WorkspaceRuntimeActivities
    from tamtree_engine.activities.skillscan import SkillScanActivities
    from tamtree_engine.activities.stranded_runs import StrandedRunActivities
    from tamtree_engine.digest import release_due_at
    from tamtree_engine.models import (
        CONVERSATION_BUSY,
        KB_INGEST_RERUN_SIGNAL,
        MAX_NESTING_DEPTH,
        SEND_HUMAN_INPUT_UPDATE,
        AppBuildInput,
        AppBuildResult,
        AppBuildScan,
        AppBuildSweepInput,
        AppBuildSweepResult,
        AppBuildTarget,
        AppDeploymentReconcileResult,
        AppImageGcInput,
        AppImageGcResult,
        AssetExpiryInput,
        AssetExpiryResult,
        AssetTrashPurgeInput,
        AssetTrashPurgeResult,
        AsyncGuardrailInput,
        BinaryGcInput,
        BinaryGcResult,
        CallbackEvent,
        CodePackageResolveFail,
        CodePackageResolveInput,
        CodePackageResolveResult,
        CollectLoopIterationInput,
        CollectPipelineCallInput,
        ComposerTurnFail,
        ComposerTurnInput,
        ComposerTurnResult,
        ConversationQueueSweepInput,
        ConversationQueueSweepResult,
        CrewMemberInput,
        CrewRunInput,
        CrewSegmentInput,
        CrewSpec,
        DigestReleaseInput,
        DigestSignal,
        DigestSweepInput,
        DigestSweepResult,
        DigestWorkflowInput,
        EgressGatewayResult,
        EmitOutputInput,
        ErrorRunInput,
        EvalCaseOutcome,
        EvalCaseRunInput,
        EvalRunInput,
        EvalRunOutput,
        EvaluateLoopConditionInput,
        ExtractUserMemoryInput,
        FinalizeConversationInput,
        FinalizeEvalRunInput,
        FinalizeLoopOutputInput,
        FinalizeRunInput,
        GuardrailDriftInput,
        GuardrailDriftTickResult,
        HumanKind,
        HumanMessage,
        IngestPlan,
        IngestResult,
        KbIngestComplete,
        KbIngestFail,
        KbIngestInput,
        KbStrandedSweepInput,
        KbStrandedSweepResult,
        KbSyncScan,
        KbSyncSweepInput,
        KbSyncSweepResult,
        LoopFailure,
        LoopPassRecord,
        MemberStep,
        NodeStepInput,
        OnlineEvalTickInput,
        OnlineEvalTickResult,
        OnlineJudgeInput,
        OnlineJudgeOutcome,
        OnlineRollupInput,
        OnlineSampleRun,
        OnlineSampleRunsInput,
        ParkCrewForHumanInput,
        ParkForApprovalInput,
        PartitionMaintenanceInput,
        PartitionMaintenanceResult,
        PersistCrewNodeOutputInput,
        PersistErrorOutputInput,
        PersistSubflowNodeOutputInput,
        PipelineCallPlan,
        PipelineCallResult,
        PlanNode,
        PollFireInput,
        PollSampleInput,
        PollSampleOutcome,
        PreparePipelineCallInput,
        PrepareWaitInput,
        PrivacyEraseInput,
        PromotionInput,
        PromotionOutcome,
        RecordPollErrorInput,
        RecordSegmentUsageInput,
        ResumeCrewFromHumanInput,
        ResumeFromApprovalInput,
        ResumeSignal,
        ResumeStepInput,
        ResumeTokenSweepInput,
        ResumeTokenSweepResult,
        RunCodeToolInput,
        RunInput,
        RunOutput,
        RunStatus,
        RuntimeReconcileInput,
        RuntimeReconcileResult,
        RuntimeSweepInput,
        RuntimeSweepResult,
        RuntimeSweepScan,
        RunToolInput,
        ScheduleFireInput,
        SearchReconcileInput,
        SearchReconcileResult,
        SegmentResult,
        SkillScanFail,
        SkillScanInput,
        SkillScanResult,
        StageCrewInput,
        StageLoopIterationInput,
        StageSubflowInput,
        StepResult,
        StepTestInput,
        StepTestOutcome,
        StepTestRun,
        StrandedRunSweepInput,
        StrandedRunSweepResult,
        SuspensionInfo,
        TakeTurnInputInput,
        TraceRetentionInput,
        TraceRetentionResult,
        WaitingStepInput,
        WorkflowPlan,
        ingest_workflow_id,
    )

    # P6.1: the sweep names the ingest queue directly. Every other child start
    # here is a *run*, whose queue is chosen per flow by an activity (§6.11);
    # an ingest has no flow and has always been TQ_HEAVY, so there is nothing
    # to decide and nothing to carry through history. CE15's `code_run`
    # activity names TQ_DEFAULT the same way: where Code steps run.
    from tamtree_engine.runtime import TQ_DEFAULT, TQ_HEAVY, TQ_TOOL
    from tamtree_engine.suspension import next_poll_interval

__all__ = [
    "AppBuildSweepWorkflow",
    "AppImageGcWorkflow",
    "AssetExpiryWorkflow",
    "AssetTrashPurgeWorkflow",
    "BinaryGcWorkflow",
    "CallbackDeliveryWorkflow",
    "CodePackageResolveWorkflow",
    "ConversationQueueSweepWorkflow",
    "CrewWorkflow",
    "DigestSweepWorkflow",
    "DigestWorkflow",
    "EvalRunWorkflow",
    "GuardrailDriftWorkflow",
    "KbIngestWorkflow",
    "KbStrandedSweepWorkflow",
    "KbSyncSweepWorkflow",
    "OnlineEvalWorkflow",
    "PartitionMaintenanceWorkflow",
    "PipelineWorkflow",
    "PollFireWorkflow",
    "PollSampleWorkflow",
    "PrivacyEraseWorkflow",
    "PromotionWorkflow",
    "ResumeTokenSweepWorkflow",
    "ScheduleFireWorkflow",
    "SearchReconcileWorkflow",
    "SkillScanWorkflow",
    "StepTestWorkflow",
    "StrandedRunSweepWorkflow",
    "TraceRetentionWorkflow",
    "WorkspaceRuntimeSweepWorkflow",
]

_INGEST_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2), backoff_coefficient=2.0, maximum_attempts=3
)
_INGEST_TIMEOUT = timedelta(minutes=30)
_INGEST_HEARTBEAT = timedelta(seconds=90)

_CONTINUE_AS_NEW_TURNS = 40  # §6.4: Continue-As-New threshold (fixed)

# T2.4 — what `maximum_attempts` now means.
#
# Since T1.3, a non-retryable `ApplicationError` short-circuits Temporal's
# retries whatever the policy says, and every deterministic classification is
# non-retryable. So an attempt budget is no longer "how many times to repeat
# any failure" — it is "how many times to repeat a `transient.*` one", which
# is what these numbers were always trying to express.
#
# Worth recording because the plan for this task assumed the opposite: these
# policies were said to specify "only `maximum_attempts`" and therefore to hot-
# retry. They do not. `RetryPolicy(maximum_attempts=N)` already carries
# temporalio's defaults of a 1 s initial interval and a 2.0 backoff
# coefficient, so the backoff the plan wanted to add has been there all along.
# The one thing genuinely missing was a ceiling: with no `maximum_interval`,
# raising an attempt budget later would stretch the wait without bound.
_RETRY_CEILING = timedelta(seconds=30)

#: DB/network-dominated work: retry a `transient.*` a handful of times with
#: backoff. The default for anything that mostly talks to Postgres.
_TRANSIENT_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=_RETRY_CEILING,
    maximum_attempts=5,
)

#: One crew segment. Safe to retry because the harness resumes from its last
#: `TenantCheckpointer` checkpoint (§6.4.1) rather than replaying the turn —
#: and after T1.3 only a `transient.*` gets here at all, which is what makes
#: three attempts a reasonable budget instead of three identical failures.
_SEGMENT_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=_RETRY_CEILING,
    maximum_attempts=3,
)

#: Crew step mode S3 (O14): a `side_effect` tool gets one attempt, because
#: running it again could act twice. An `idempotent` one retries like any
#: other network work (`_TRANSIENT_RETRY`).
_TOOL_ONCE = RetryPolicy(maximum_attempts=1)
#: `run_tool` beats every 10 s while its tool runs (a background task).
_TOOL_HEARTBEAT = timedelta(seconds=30)
#: Over the tool's own `ToolLimits.timeout_s`: staging, and the result write.
_TOOL_GRACE = timedelta(seconds=30)
#: R2's rule for a failure that is a result rather than the turn's end.
_TOOL_FAILURE_IS_A_RESULT = frozenset({ErrorCategory.TRANSIENT, ErrorCategory.PLATFORM})

#: A polling trigger's fetch reaches a tenant's own endpoint, so it backs off
#: further before giving up and recording a fail-soft health error (I8).
_POLL_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=_RETRY_CEILING,
    maximum_attempts=3,
)

#: D1b: a sample fetch is one request with no retries; the editor waits on it.
_POLL_SAMPLE_TIMEOUT = timedelta(seconds=60)

#: CE15: `code_run` calls one agent may make between human replies.
CODE_RUN_MAX_CALLS = 20

_HOUSEKEEPING_TIMEOUT = timedelta(seconds=30)
# Housekeeping is exactly that shape — a short transaction against the run
# tables — so it takes the transient policy unchanged.
_HOUSEKEEPING_RETRY = _TRANSIENT_RETRY
# T9.2 GC sweeps the whole `ws/` listing (bounded by `max_deletes` deletes, but
# the listing itself can be large), so it gets a roomier start-to-close than the
# per-workspace housekeeping calls.
_GC_TIMEOUT = timedelta(minutes=15)
# P6.4 memory extraction makes an LLM + embedding call, so it needs a longer
# window than the other housekeeping activities; retries are bounded (the write
# is idempotent on a deterministic memory id) and any final failure is swallowed
# so a best-effort step can never fail an already-succeeded run.
_MEMORY_TIMEOUT = timedelta(seconds=120)
_MEMORY_RETRY = RetryPolicy(maximum_attempts=2)
# P7.1 async guardrail tier (§6.5 catalog: 300 s / 3 retries). Best-effort like
# memory extraction: verdicts land in guardrail_events after the response
# already streamed, so a judge outage never fails a finished step or run.
_ASYNC_GUARDRAIL_TIMEOUT = timedelta(seconds=300)
_ASYNC_GUARDRAIL_RETRY = RetryPolicy(maximum_attempts=3)
# §20.3 one composer turn: a bounded agent loop (MAX_MODEL_CALLS) over tool
# calls that only touch an in-memory draft, so 10 minutes is generous. Single
# attempt — see `ComposerWorkflow`.
_COMPOSER_TIMEOUT = timedelta(minutes=10)
_COMPOSER_HEARTBEAT = timedelta(seconds=90)
_COMPOSER_RETRY = RetryPolicy(maximum_attempts=1)

# Engine API E1: 60 s x 5, the §6.5 activity-catalog row for `emit_output`.
# Backoff is Temporal's default (1 s, doubling), so five tries span about
# 15 s of waiting plus the attempts themselves.
_EMIT_TIMEOUT = timedelta(seconds=60)
_EMIT_RETRY = RetryPolicy(maximum_attempts=5)
# Engine API E1: marks the histories that may start a delivery workflow.
_CALLBACKS_PATCH = "engine-api-callbacks"
# sheet-records: a failed or cancelled run gives back the records it took. A new
# activity in `_finalize`, so runs already in flight replay without it.
_RELEASE_CLAIMS_PATCH = "records-release-claims"
# Crew lead panel: a crew that runs out of turns follows `on_max_iterations`
# (fail by default) instead of finishing "succeeded" with no answer, and never
# rolls over into a run with no turns left. Runs already in flight replay the
# old way.
_CREW_TURN_LIMIT_PATCH = "crew-turn-limit"
# Crew step mode (Phase H S4): a segment is one model call, with its own
# timeouts, and the run may roll over when Temporal suggests it. Deprecated
# 2026-11-09 (O16): step mode is the only path and no run that began in
# process is still open, so every history either carries the marker or
# starts without it on the step path.
_CREW_STEP_MODE_PATCH = "crew-step-mode"
#: A step is one model call: G2's 600 s call deadline (`CREW_CALL_DEADLINE_S`
#: in `tamtree_ai.providers`, restated, as the engine does not import it) plus
#: 60 s for the step's load, save and in-process tools.
_STEP_TIMEOUT = timedelta(seconds=600 + 60)
#: B1's per-chunk progress beats while the call streams.
_STEP_HEARTBEAT = timedelta(seconds=60)
# Chat midturn message B3: a chat turn's ending starts the conversation's next
# queued turn (`advance_conversation`) instead of only clearing the pointer
# (`finalize_conversation`). Runs already in flight replay the old activity.
_CREW_ADVANCE_PATCH = "crew-advance-conversation"
# SEC5 (security sweep S2): a crew step's child carries `untrusted_channel` from
# the run's trigger, which `stage_crew_input` now reports. A pipeline already
# past that activity when the release lands replays without reading it.
_CREW_NODE_TRUST_PATCH = "crew-node-trigger-trust"
# O9 (design §4.1): how long a turn started by Update-with-Start waits for the
# Update carrying its message before reading it from Postgres instead.
_FIRST_INPUT_WAIT = timedelta(seconds=30)


async def _run_async_guardrails(inp: AsyncGuardrailInput) -> None:
    """Fire the post-response guardrail tier, swallowing any failure."""
    try:
        await workflow.execute_activity_method(
            GuardrailActivities.run_async_guardrails,
            inp,
            start_to_close_timeout=_ASYNC_GUARDRAIL_TIMEOUT,
            heartbeat_timeout=timedelta(seconds=90),
            retry_policy=_ASYNC_GUARDRAIL_RETRY,
        )
    except ActivityError:
        workflow.logger.warning("async guardrail activity failed", exc_info=True)


async def _start_error_flow(
    inp: RunInput,
    error_flow_id: str | None,
    *,
    failed_node_id: str | None,
    message: str | None,
) -> None:
    """P9.2 error workflows: after a *top-level* run finalizes `failed`,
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
    """§6.6: `retry_on_fail` maps to the activity RetryPolicy — up to
    `max_retries` (≤ 5) retries, exponential backoff base 2 s."""
    if not node.retry_on_fail:
        return RetryPolicy(maximum_attempts=1)
    return RetryPolicy(
        initial_interval=timedelta(seconds=2),
        backoff_coefficient=2.0,
        maximum_attempts=node.max_retries + 1,
    )


# DP-C/C7: a node-step activity paused on a breakpoint must not be timed out or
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
    """§17.13 (D-CF11): the policy for a step the workflow dispatches again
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
    """Surface the §6.7 EXPR_ERROR code; other causes keep their type name."""
    cause = error.cause
    if isinstance(cause, ApplicationError) and cause.type:
        return "EXPR_ERROR" if cause.type == "ExpressionError" else cause.type
    return "NODE_ERROR"


def _error_message(error: ActivityError) -> str:
    cause = error.cause
    return str(cause.message) if isinstance(cause, ApplicationError) else str(cause or error)


def _ingest_error_message(error: ActivityError, plan: IngestPlan) -> str:
    """The message a KB document's `error` field carries (T4.1).

    Everything but a timeout reads better as whatever the pipeline raised, so
    that is the default. A timeout does not: what reached the user was
    `activity Heartbeat timeout`, which names a Temporal mechanism, says nothing
    about their document, and gives no hint that size was the cause. It was the
    single most confusing thing about the 20 MB PDF failure — three identical
    lines naming a concept the user has never heard of.

    Named rather than inlined at the call site so the string is testable without
    a workflow environment.

    Matched against `ActivityTimeoutError` — Temporal's, not the builtin. They
    are unrelated classes (see the import), so testing this against the builtin
    would pass while the real heartbeat timeout fell straight through to the
    default branch and printed the very string this exists to replace.
    """
    cause = error.cause
    if isinstance(cause, ActivityTimeoutError):
        what = plan.title or plan.uri or "This document"
        return (
            f"{what} took too long to process and was stopped after"
            f" {int(_INGEST_TIMEOUT.total_seconds() // 60)} minutes."
            " Very large or scanned documents can exceed it — try splitting it into"
            " smaller documents, or removing pages that are images rather than text."
        )
    found = _found_run_error(error)
    # No classified record: a failure that never passed the boundary (an
    # in-flight ingest across a deploy, an activity's own ApplicationError).
    return ingest_failure_text(found) if found is not None else _error_message(error)


#: Knowledge indexing 1.1: what a document's reader is told for a failure the
#: boundary sanitized. The generic sentences talk about "this run" and "your
#: workflow configuration", and an ingest is neither.
_INGEST_TRANSIENT_TEXT: dict[str, str] = {
    "transient.store_unreachable": (
        "Couldn't reach this knowledge base's vector store, so the document wasn't"
        " indexed. Check that the store is running and its connection is right,"
        " then re-ingest."
    ),
    "transient.llm_provider": (
        "The embedding provider is rate-limiting or unavailable, so the document"
        " wasn't indexed. Re-ingest to try again, or try later."
    ),
    "transient.network": (
        "A service this document needs (its source, the embedding provider or the"
        " vector store) didn't answer, so it wasn't indexed. Re-ingest to try again."
    ),
}
_INGEST_TRANSIENT_FALLBACK = (
    "A temporary problem stopped this document from being indexed. Re-ingest to try again."
)
_INGEST_PLATFORM_TEXT = (
    "Something went wrong on our side while indexing this document. It isn't"
    " caused by the document or the knowledge base's settings."
)


def ingest_failure_text(run_error: RunError) -> str:
    """The `kb_documents.error` sentence for a classified ingest failure.

    A code whose sentence the boundary kept (a `workflow.`/`resource.` one,
    such as `workflow.embedding_drift`) is already written for the reader and
    is used as it stands. A sanitized one (`transient.`, `platform.`) gets
    knowledge copy instead, after the retries are spent, with the support ref
    the operator's error report is filed under."""
    if run_error.category is ErrorCategory.TRANSIENT:
        text = _INGEST_TRANSIENT_TEXT.get(run_error.code, _INGEST_TRANSIENT_FALLBACK)
    elif run_error.category is ErrorCategory.PLATFORM:
        text = _INGEST_PLATFORM_TEXT
    else:
        return run_error.message
    return f"{text} Ref: {run_error.ref}."


def _run_error(error: BaseException) -> RunError:
    """The classified `RunError` behind a failure, rehydrated.

    The activity boundary put it in the `ApplicationError`'s details, so this
    walks the Temporal cause chain looking for it. A cause that predates the
    boundary — an in-flight run across a deploy, or a failure raised by
    workflow code itself — has none, and falls back to a sanitized
    `platform.unexpected`: the safe default, and never the raw text.
    """
    found = _found_run_error(error)
    return found if found is not None else RunError.sanitized("platform.unexpected")


def _found_run_error(error: BaseException) -> RunError | None:
    """The `RunError` the boundary attached somewhere in the cause chain."""
    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        found = run_error_of(cause)
        if found is not None:
            return found
        cause = getattr(cause, "cause", None) or cause.__cause__
    return None


def _step_findings(error: BaseException) -> list[dict[str, Any]] | None:
    """The failed step's findings, found down the cause chain the way
    `_run_error` finds its `RunError` (C1)."""
    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        found = findings_of(cause)
        if found is not None:
            return found
        cause = getattr(cause, "cause", None) or cause.__cause__
    return None


async def _fail_undispatched_run(run: RunInput, error: BaseException) -> None:
    """Terminalize a run row whose workflow never started (T2.1).

    The trigger workflows commit the run row in an activity and *then* start
    the child. Between those two steps the run belongs to nobody: if the
    dispatch fails, no `PipelineWorkflow` exists to finalize it. Best-effort —
    the fire is failing anyway, and a second failure here helps no one.
    """
    err = _run_error(error)
    try:
        await workflow.execute_activity_method(
            PipelineActivities.finalize_run,
            FinalizeRunInput(run=run, status="failed", error=err),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
    except Exception:
        workflow.logger.warning(
            "could not finalize undispatched run %s (ref=%s)", run.run_id, err.ref, exc_info=True
        )


def _child_run_error(message: str | None) -> RunError:
    """A classified record for a child outcome that carries only prose.

    Every child that reached an activity has its `RunOutput.run_error` set by
    the boundary; this covers the ones that never did — the nesting-depth
    guard, a staged-input contract violation, a loop that ran out of passes.
    All of those are authoring defects, so they keep their sentence.
    """
    return RunError.of("workflow.invalid_definition", message or "the run failed")


def _is_tenant_fault(error: RunError) -> bool:
    """D-E9: whose failure this is, and therefore whether the *workflow*
    failed or merely reported a business outcome.

    A tenant's typo and our schema drift must not look the same in Temporal's
    workflow-failure metrics — otherwise you cannot alert on either.
    """
    return error.category in (ErrorCategory.WORKFLOW, ErrorCategory.RESOURCE)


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
class ScheduleFireWorkflow:
    """One Temporal-Schedule fire (P3.3): create the run row (§6.2 "created
    by the schedule"), then start the `PipelineWorkflow` child on the flow's
    queue and complete — ABANDON keeps the child running, so the Schedule's
    skip overlap policy meters *fires*, never long pipelines."""

    @workflow.run
    async def run(self, inp: ScheduleFireInput) -> str | None:
        start = await workflow.execute_activity_method(
            PipelineActivities.create_scheduled_run,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        if start is None:  # deactivated/unpublished between fire and run
            return None
        run = RunInput(
            run_id=start.run_id,
            flow_id=inp.flow_id,
            flow_version=start.flow_version,
            workspace_id=inp.workspace_id,
        )
        try:
            # A replayed fire may find its run already started — idempotent.
            with contextlib.suppress(WorkflowAlreadyStartedError):
                await workflow.start_child_workflow(
                    PipelineWorkflow.run,
                    run,
                    id=f"run-{start.run_id}",
                    task_queue=start.task_queue,
                    parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                )
        except (asyncio.CancelledError, CancelledError):
            raise
        except Exception as error:
            # T2.1: the run row is already committed. If the child never
            # starts, nothing else will ever finalize it — it would sit
            # `queued` forever, which every surface reads as "about to run".
            await _fail_undispatched_run(run, error)
            raise
        return start.run_id


@workflow.defn
class PollFireWorkflow:
    """One polling-trigger fire (P12.1 TR1): fetch + dedupe in an activity,
    then — only when there is something new — start the `PipelineWorkflow`
    child on the flow's queue (`ScheduleFireWorkflow` pattern: the run row and
    cursor advance commit atomically in the activity, ABANDON keeps the child
    running so the Schedule's SKIP overlap policy meters *fires*, never
    pipelines).

    Fail-soft (I8): the fetch/dedupe activity retries a bounded number of times;
    on final failure the workflow records a sanitized error on `trigger_state`
    and completes, so one broken endpoint never blocks the Schedule or other
    tenants. `per_item` mode returns several runs — one child each.
    """

    @workflow.run
    async def run(self, inp: PollFireInput) -> list[str]:
        try:
            triggered = await workflow.execute_activity_method(
                PipelineActivities.execute_poll,
                inp,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=_POLL_RETRY,
            )
        except ActivityError as error:
            # Bounded retries exhausted: record the sanitized error and complete
            # (observability never blocks execution — P7.6).
            await workflow.execute_activity_method(
                PipelineActivities.record_poll_error,
                RecordPollErrorInput(fire=inp, message=_error_message(error)),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            return []
        started: list[str] = []
        for run in triggered:
            child = RunInput(
                run_id=run.run_id,
                flow_id=inp.flow_id,
                flow_version=run.flow_version,
                workspace_id=inp.workspace_id,
            )
            try:
                # A replayed fire may find its run already started — idempotent;
                # ABANDON keeps the child running so SKIP overlap meters *fires*.
                with contextlib.suppress(WorkflowAlreadyStartedError):
                    await workflow.start_child_workflow(
                        PipelineWorkflow.run,
                        child,
                        id=f"run-{run.run_id}",
                        task_queue=run.task_queue,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    )
            except (asyncio.CancelledError, CancelledError):
                raise
            except Exception as error:  # T2.1 — see `ScheduleFireWorkflow`
                await _fail_undispatched_run(child, error)
                raise
            started.append(run.run_id)
        return started


# Continue-As-New bound for `DigestWorkflow`: each added item is one signal and
# usually one status read, so 200 keeps a busy key's history to roughly a
# thousand events however long the client keeps commenting.
_DIGEST_SIGNALS_BEFORE_CONTINUE = 200


@workflow.defn
class PollSampleWorkflow:
    """Version clarity D1b: "Fetch sample now" — one fetch of a polling
    trigger's source on the draft, answered to the API in the request. Runs on
    tq-io like a fire (I1 fairness: a sample is a poll), but it is not a fire:
    no Schedule, no trigger row, no run. One attempt — the author pressed a
    button once, and a retry would be a second request to their endpoint."""

    @workflow.run
    async def run(self, inp: PollSampleInput) -> PollSampleOutcome:
        return await workflow.execute_activity_method(
            PipelineActivities.sample_poll,
            inp,
            start_to_close_timeout=_POLL_SAMPLE_TIMEOUT,
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


@workflow.defn
class DigestWorkflow:
    """Digest (D3/D4): one workflow per `(workspace, digest name, key)`,
    started by the first *Add to Digest* for the key and signalled by every
    later one (`signal_with_start`). Temporal handles one workflow id at a
    time, which is what makes concurrent adds to one key safe without a lock.

    The items are rows, not history (D2): a signal says only *when*, and the
    loop re-reads the key's count and first/last times from the database. It
    releases at `min(last + quiet, first + max_wait)`, at once when
    `max_items` are waiting, or on a `release_now` signal (DG3, *Release
    now*). A release claims the rows and creates the run in one activity
    transaction, then starts `PipelineWorkflow` exactly as `PollFireWorkflow`
    does. When nothing is waiting, the workflow ends — it only exists while
    items do (R1).

    A digest that is no longer active (deactivated, unpublished) ends the
    workflow and leaves its rows waiting; activation starts it again (D7)."""

    def __init__(self) -> None:
        self._signals = 0  # this run's signals, for the Continue-As-New bound
        self._unseen = 0  # signals since the last status read
        self._release_now = False

    @workflow.signal
    def item_added(self, signal: DigestSignal) -> None:
        self._signals += 1
        self._unseen += 1

    @workflow.signal
    def release_now(self) -> None:
        self._release_now = True

    @workflow.run
    async def run(self, inp: DigestWorkflowInput) -> int:
        key = inp.key
        release_seq = inp.release_seq
        started = 0
        release_at_once = False
        while True:
            if (
                self._signals >= _DIGEST_SIGNALS_BEFORE_CONTINUE
                or workflow.info().is_continue_as_new_suggested()
            ):
                # The items are in the database, so nothing is carried but the
                # release counter that keeps idempotency keys unique.
                workflow.continue_as_new(DigestWorkflowInput(key=key, release_seq=release_seq))
            self._unseen = 0
            status = await workflow.execute_activity_method(
                DigestActivities.digest_status,
                key,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            settings = status.settings
            if settings is None or status.count == 0 or status.first_at is None:
                if self._unseen:
                    continue  # an add landed while we were reading (R2)
                return started
            due_now = release_at_once or self._release_now or status.count >= settings.max_items
            if not due_now:
                due = release_due_at(
                    first_at=status.first_at,
                    last_at=status.last_at or status.first_at,
                    settings=settings,
                )
                remaining = (due - workflow.now()).total_seconds()
                if remaining > 0:
                    try:
                        await workflow.wait_condition(
                            lambda: self._unseen > 0 or self._release_now,
                            timeout=timedelta(seconds=remaining),
                        )
                        continue  # a new item restarts the quiet period: read again
                    except TimeoutError:
                        pass
            self._release_now = False
            release = await workflow.execute_activity_method(
                DigestActivities.release_digest,
                DigestReleaseInput(key=key, release_seq=release_seq),
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            if release.retry_after_s is not None:
                # Admission refused (budget, quota, inactive flow): nothing was
                # claimed. Ask again later, or sooner on *Release now*.
                with contextlib.suppress(TimeoutError):
                    await workflow.wait_condition(
                        lambda: self._release_now,
                        timeout=timedelta(seconds=release.retry_after_s),
                    )
                release_at_once = True
                continue
            release_at_once = release.more_waiting
            if not release.runs or release.flow_id is None:
                continue
            release_seq += 1
            for triggered in release.runs:
                child = RunInput(
                    run_id=triggered.run_id,
                    flow_id=release.flow_id,
                    flow_version=triggered.flow_version,
                    workspace_id=key.workspace_id,
                )
                try:
                    # ABANDON: the release is done once the run has started; the
                    # run's own retries and error flow take it from there (R5).
                    with contextlib.suppress(WorkflowAlreadyStartedError):
                        await workflow.start_child_workflow(
                            PipelineWorkflow.run,
                            child,
                            id=f"run-{triggered.run_id}",
                            task_queue=triggered.task_queue,
                            parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                        )
                except (asyncio.CancelledError, CancelledError):
                    raise
                except Exception as error:  # T2.1 — see `ScheduleFireWorkflow`
                    # The rows belong to this run now, so the failed run is
                    # where the author finds them; the key carries on.
                    await _fail_undispatched_run(child, error)
                    continue
                started += 1


@workflow.defn
class CallbackDeliveryWorkflow:
    """One outbound callback (engine API E1): run `emit_output` under the
    §6.5 retry policy, then end. Started, and abandoned, by the run it
    reports on, with the delivery id as its workflow id.

    A receiver that is still failing after five attempts is the customer's
    to fix, not an operator signal, so the workflow completes with a warning
    rather than failing (D-E9's line between their fault and ours)."""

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
        # parked `CrewWorkflow` uses (§6.8). One vocabulary for "a person
        # answered", so the cross-run approval inbox (§16, post-v1) sits on one
        # mechanism instead of two.
        self._inbox: list[HumanMessage] = []
        # T2.1: has this workflow already driven the run row to a terminal
        # status? The outer catch-all uses it so a path that failed *after*
        # finalizing does not finalize twice.
        self._finalized = False
        # Engine API E1: from the plan. False until it loads, so a run that
        # fails before it has a plan delivers nothing.
        self._callbacks = False
        # §17.13: token_id -> event_ref for every `resume_step` received. Kept
        # even for a token this workflow is not waiting on yet — a callback can
        # beat the activity that prepared it — and dropped with the workflow.
        self._resumed: dict[str, str] = {}

    @workflow.signal
    def human_input(self, msg: HumanMessage) -> None:
        self._inbox.append(msg)

    @workflow.signal
    def resume_step(self, signal: ResumeSignal) -> None:
        """§17.13: the resume route spent a token and stored its callback.
        Idempotent by `token_id`, which is what lets the route re-send after a
        lost acknowledgement (review R6)."""
        self._resumed.setdefault(signal.token_id, signal.event_ref)

    async def _finalize(self, fin: FinalizeRunInput) -> RunOutput:
        """The single terminal-bookkeeping call site (§6.2). Every path that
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
        """Engine API E1/E3: start the callback for one edge of this run, then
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
        """T2.1 outer catch-all: no fault leaves this workflow with the run row
        non-terminal.

        The per-node handling inside `_execute` covers the node-step failures
        the on_error matrix describes; this covers everything between them —
        `load_execution_plan`, the housekeeping activities, finalize itself.
        Without it a plan-load failure left the run `queued`/`running` forever
        with nothing in the workspace to explain why.
        """
        try:
            return await self._execute(inp)
        except (asyncio.CancelledError, CancelledError):
            # A user-initiated cancel (`POST /runs/{id}/cancel` → Temporal's
            # native workflow cancel) landing here mid-execution — anywhere
            # `_run_approval`'s own catch did not already handle it. Same
            # finalize-then-raise shield, generalized: T2.1's "no fault leaves
            # the run row non-terminal" invariant does not carve out a cancel.
            # A nested child shares the parent's run row and must not
            # finalize it — the parent's own cancel does that.
            if not inp.nested and not self._finalized:
                # Through `_finalize`, so a cancelled run is delivered too.
                await asyncio.shield(self._finalize(FinalizeRunInput(run=inp, status="cancelled")))
            raise  # Temporal's own control flow, never a tenant fault
        except Exception as error:
            return await self._fail_terminally(inp, error)

    async def _fail_terminally(self, inp: RunInput, error: Exception) -> RunOutput:
        """Drive the run to `failed`, then decide whether the *workflow* failed.

        D-E9: a tenant's broken config is a business outcome — the workflow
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
        down), log and let the §10.4 housekeeping sweep reconcile the run —
        raising here would only replace one lost run with two."""
        try:
            await self._finalize(
                FinalizeRunInput(run=inp, status="failed", failed_node_id=err.node_id, error=err)
            )
        except Exception:
            workflow.logger.warning(
                "could not finalize run %s as failed (ref=%s)", inp.run_id, err.ref, exc_info=True
            )

    async def _execute(self, inp: RunInput) -> RunOutput:
        plan = await workflow.execute_activity_method(
            PipelineActivities.load_execution_plan,
            inp,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_TRANSIENT_RETRY,  # a plan load is a DB read
        )
        self._callbacks = plan.callbacks
        # Pinned upstream outputs arrive pre-completed (P3.4): their docs are
        # already persisted, so downstream nodes read them like any other.
        results: dict[str, StepResult] = {result.step_id: result for result in plan.precompleted}
        # §6.7 `$vars` (D-V1): the run's variables live here, in workflow state,
        # which Temporal already persists and replays. No table, no I/O, and no
        # locking — `run` is a sequential `for` with an await per node (D-V2),
        # so there is no concurrent write to race with.
        variables: dict[str, Any] = dict(plan.variable_defaults)
        for node in plan.nodes:  # explicit, stored order — deterministic (§6.3)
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
                        await workflow.sleep(delay)  # durable timer (§6.6)
                elif node.wait_seconds > 0:
                    await workflow.sleep(node.wait_seconds)  # durable timer (§6.6)
                # Wait passes items through; downstream input loading resolves
                # its edges transitively (activities), so it "emits" on main.
                results[node.id] = StepResult(
                    step_id=node.id, status="succeeded", emitted_ports=["main"]
                )
                continue
            if node.role == "approval":  # §6.8 human gate in a pipeline
                try:
                    results[node.id] = await self._run_approval(inp, node, variables)
                except ActivityError as error:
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
            if node.role == "crew":  # crew-as-node child workflow (P4.10b)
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
            if node.role == "subflow":  # Execute Sub-workflow child (P9.2)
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
            if node.role == "loop":  # §WS2 Loop: the body flow, pass after pass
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
                    # §17.13 "until a webhook is called" — the only Wait that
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
                # §6.7 `$vars` (D-V4): a step's writes land only when it
                # succeeded — the failure paths above jump straight past this,
                # so a node that raised leaves no half-written state behind.
                variables.update(results[node.id].variable_updates)
                if node.role == "agent" and results[node.id].output_ref:
                    # P7.1 async guardrail tier (WS4): judge the agent step's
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
                # P4.9 kill-switch: the step's ledger write tipped the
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
        """One node step (§6.5), and — only when it suspends — its wait
        (§17.13). The first dispatch is scheduled exactly as it always was, so
        a history with no suspended step replays unchanged; everything after
        is reached only through `status == "suspended"`, which no earlier
        history contains, so no `workflow.patched` marker is needed.

        A resumed half that reports a failure is retried the explicit way
        (D-CF11): the step is dispatched again as the next attempt, after the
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
        """§17.13 (§5.5): a Wait "until a webhook is called". The token is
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
        """§17.13 (§5.3): wait for the callback, or poll, until `deadline`.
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
        """P4.9/P4.10 kill-switch: cancel the run at a boundary. For a nested
        pipeline `finalize_run` records nothing (the parent owns the run row)
        but still returns `cancelled`, so the calling crew propagates up."""
        return await self._finalize(
            FinalizeRunInput(run=inp, status="cancelled", cancel_reason="budget_exceeded")
        )

    async def _run_crew_child(self, inp: RunInput, plan: WorkflowPlan, node: PlanNode) -> RunOutput:
        """P4.10b crew-as-node: run the referenced crew as a child workflow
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
            return RunOutput(run_id=inp.run_id, status="failed", error=_error_message(error))
        # SEC5: trigger data reaches the crew as its opening message, so a run
        # that came in on an external channel gates its agents' side-effecting
        # tools. A pre-SEC5 history recorded no result here (None).
        untrusted = (
            workflow.patched(_CREW_NODE_TRUST_PATCH)
            and stage is not None
            and stage.untrusted_channel
        )
        try:
            return await workflow.execute_child_workflow(
                CrewWorkflow.run,
                CrewRunInput(
                    run_id=inp.run_id,
                    flow_id=node.crew_flow_id or "",
                    flow_version=node.crew_flow_version or 0,
                    workspace_id=inp.workspace_id,
                    step_prefix=prefix,
                    simulate=inp.simulate,  # P7.4: the whole run tree simulates
                    # Synthetic thread: a stable, run-scoped conversation id so
                    # the nested crew's checkpoints never touch a real thread.
                    conversation_id=f"{inp.run_id}:{prefix}",
                    max_cost_usd=node.crew_max_cost_usd,  # CE13: the step's cap wins
                    output_schema=node.crew_output_schema,  # CE14: so does its shape
                    untrusted_channel=untrusted,
                ),
                id=f"run-{inp.run_id}-{prefix}",
                task_queue=node.crew_task_queue or plan.task_queue,
            )
        except ChildWorkflowError as error:
            return RunOutput(run_id=inp.run_id, status="failed", error=str(error.cause or error))

    async def _run_subflow_child(
        self, inp: RunInput, plan: WorkflowPlan, node: PlanNode
    ) -> RunOutput:
        """P9.2 Execute Sub-workflow: stage the input contract, then run the
        referenced pipeline as a child workflow that shares this run's row
        (prefixed steps, P4.10 rules). Contract violations and child failures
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
            return RunOutput(run_id=inp.run_id, status="failed", error=_error_message(error))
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
                    simulate=inp.simulate,  # P7.4: the whole run tree simulates
                ),
                id=f"run-{inp.run_id}-{prefix}",
                task_queue=node.subflow_task_queue or plan.task_queue,
            )
        except ChildWorkflowError as error:
            # `error.cause` is only the wrapper ("Activity task failed"); the
            # sentence the author needs is the innermost one. The Loop branch
            # already unwrapped it — this folds the same fix into the path Loop
            # copied, so a child's real reason survives to the parent's error.
            return RunOutput(run_id=inp.run_id, status="failed", error=_child_error_message(error))

    async def _run_approval(
        self, inp: RunInput, node: PlanNode, variables: dict[str, Any]
    ) -> StepResult:
        """§6.8 in a pipeline: park the run until a person decides.

        `wait_condition` is the whole mechanism — zero compute while parked, no
        polling, no timer to reconcile, and a history that stays bounded because
        a pipeline parks at most once per approval node (which is why this
        copies `CrewWorkflow`'s inbox and *not* its Continue-As-New machinery).

        Silence rejects unless the author deliberately said otherwise: §6.8's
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
        # Engine API E3: tell the app a person is needed, so it can notify one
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
        except asyncio.CancelledError:
            # A parked run is the one an operator most often cancels — it can
            # sit here for a day. Without this the workflow would end while the
            # run row stayed at `awaiting_human` forever, which reads as "still
            # waiting for you" on every surface. `awaiting_human → cancelled` is
            # an allowed §6.2 transition; the shield is what lets the finalize
            # activity run at all once cancellation has been delivered.
            await asyncio.shield(self._finalize(FinalizeRunInput(run=inp, status="cancelled")))
            raise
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

    async def _run_loop(
        self, inp: RunInput, plan: WorkflowPlan, node: PlanNode, variables: dict[str, Any]
    ) -> StepResult | RunOutput:
        """§WS2 Loop: run the body flow pass after pass (D-L1).

        The iteration lives here, in workflow code, so the graph stays acyclic
        and Temporal replays the repetition deterministically — no loop-back
        edge ever exists for `compute_execution_order` or branch pruning to
        trip over. Each pass is an ordinary child `PipelineWorkflow` sharing
        this run's row, namespaced `{node}:{k}.`; the colon (D-L5) keeps a
        500-pass loop at exactly one nesting level, because the depth guard
        counts dots.

        `for_each` walks batches of this node's input items until they run out;
        `while` feeds each pass's output back in and asks an activity, after
        every pass, whether to go round again (D-L3/D-L4 — do-while, and the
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
                return RunOutput(run_id=inp.run_id, status="failed", error=_error_message(error))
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
                # D2: refuse a list this loop cannot finish, before it starts.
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
                        simulate=inp.simulate,  # P7.4: the whole run tree simulates
                    ),
                    id=f"run-{inp.run_id}-{prefix}",
                    task_queue=node.loop_task_queue or plan.task_queue,
                )
            except ChildWorkflowError as error:
                child = RunOutput(
                    run_id=inp.run_id, status="failed", error=_child_error_message(error)
                )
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
                return RunOutput(run_id=inp.run_id, status="failed", error=_error_message(error))
            if collected.status == "failed":
                # D5: a body that judged its own work a failure fails its pass,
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
                            # D-L6: the parent's variables are read-only in here
                            # and frozen for the whole loop — a `Set Variable` in
                            # the body writes the body's own scope, never this one.
                            variables=dict(variables),
                        ),
                        start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                        retry_policy=_HOUSEKEEPING_RETRY,
                    )
                except ActivityError as error:
                    # An unreadable condition is an authoring defect, but it
                    # still leaves through the node's on_error matrix rather
                    # than escaping the workflow — otherwise the run row would
                    # never be finalized and the run would hang as "running".
                    return RunOutput(
                        run_id=inp.run_id, status="failed", error=_error_message(error)
                    )
                if not keep_going:
                    capped = False
                    break
        if capped and node.loop_mode == "while" and node.loop_on_max_iterations == "fail":
            # D-L7: a `while` that ran out of passes never saw its condition go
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


async def _run_parked_tool(inp: CrewRunInput, tool: dict[str, Any]) -> dict[str, Any]:
    """Crew step mode S3: run one parked tool call on `tq-tool` and return
    what the call resumes with. Its retry class picks the policy (O14),
    its own timeout bounds the attempt, and `fairness_key` keeps one busy
    workspace from starving the others on the shared queue (O13).

    A failure that is still a failure after its retries is the lead's to
    handle, as on the in-process path (R2): an outage, a timeout or our own
    bug comes back as the error the model reads. A `workflow`/`resource`
    fault is the tenant's configuration and still fails the turn."""
    spec = tool.get("spec") or {}
    limits = tool.get("limits") or {}
    timeout = timedelta(seconds=int(limits.get("timeout_s") or 60)) + _TOOL_GRACE
    try:
        result: dict[str, Any] = await workflow.execute_activity_method(
            CrewActivities.run_tool,
            RunToolInput(
                run=inp,
                call_id=str(tool.get("call_id", "")),
                spec=spec,
                input=tool.get("input") or {},
                idempotency_key=str(tool.get("idempotency_key", "")),
                limits=limits,
            ),
            task_queue=TQ_TOOL,
            start_to_close_timeout=timeout,
            heartbeat_timeout=_TOOL_HEARTBEAT,
            retry_policy=(_TRANSIENT_RETRY if spec.get("retry") == "idempotent" else _TOOL_ONCE),
            priority=Priority(fairness_key=inp.workspace_id),
        )
    except ActivityError as error:
        failure = _run_error(error)
        if failure.category not in _TOOL_FAILURE_IS_A_RESULT:
            raise
        who = f"The tool {spec['id']}" if spec.get("id") else "A tool"
        sentence = failure.message.rstrip(".")
        # `failed`: the call raised rather than answered, so the model reads
        # an error result with the code and ref, as on the in-process path
        # (`tamtree_ai.tool_failures`), not an ordinary `ok: false` answer.
        return {
            "ok": False,
            "failed": True,
            "error": f"{who} failed: {sentence}. No result came back.",
            "code": failure.code,
            "ref": failure.ref,
        }
    return result


async def _run_code_call(
    inp: CrewRunInput,
    call: dict[str, Any],
    ordinal: str,
    member: MemberStep | None = None,
) -> dict[str, Any]:
    """CE15: one `code_run` call on engine-workers (`tq-default`), never in
    the ai-worker that ran the step. The caller keeps the per-turn cap.
    `member` (crew economy B1): a member's call uses its own scratch doc. An
    argument of the same activity, so a replay schedules the same command."""
    result: dict[str, Any] = await workflow.execute_activity_method(
        CrewActivities.run_code_tool,
        RunCodeToolInput(
            run=inp,
            ordinal=ordinal,
            code=str(call.get("code", "")),
            data=call.get("data"),
            files=[str(name) for name in call.get("files") or []],
            member_lead_turn=member.lead_turn if member is not None else None,
            member_call_id=member.call_id if member is not None else None,
        ),
        task_queue=TQ_DEFAULT,
        # 30 s of code plus staging; the sandbox kills the code at 30 s.
        start_to_close_timeout=timedelta(seconds=90),
        # A busy workspace (2 at once) retries; a run is never repeated
        # for a failure of the code itself, which is an ordinary result.
        retry_policy=_TRANSIENT_RETRY,
    )
    return result


#: Crew step mode S4b: why a member's child stopped short of a reply, when the
#: lead's run has to stop with it (`_tool_calls_resume`).
_MEMBER_STOPS = ("budget_exceeded", "cost_capped")


@workflow.defn
class CrewMemberWorkflow:
    """Crew step mode S4b: one delegation. The lead's `task` call parked as a
    `delegate` request, and this child runs that member's step loop on its own
    thread: one model call per step through `run_crew_segment`, its parked
    tools as `run_tool` activities (S3), until it answers.

    It returns what the lead's `task` resumes with (`tamtree_ai.delegate`):
    `{"ok": true, "reply" | "reply_ref", "read_untrusted", "binary"}`, or
    `{"ok": false, "error"}` for a member that ran out of turns. A step that
    failed for good fails the child; the parent decides whether that is a
    result for the lead (R2) or the end of the turn. `"stop"` marks a
    run-wide stop (the workspace budget, the cost cap): the parent ends the
    run, as it would for its own step.

    S4b-3: a member that asks a person, or waits on an approval, ends this
    child with `"awaiting"` (the question) and where it got to (`"turns"`,
    `"member"`). The parent asks in the conversation, as for the lead, and
    starts the member's next child with the reply; the member's thread holds
    the rest. The child holds no wait of its own, so the conversation's one
    inbox stays the parent's."""

    def __init__(self) -> None:
        self._code_runs = 0

    @workflow.run
    async def run(self, inp: CrewMemberInput) -> dict[str, Any]:
        member = inp.member
        resume: Any = inp.resume_value
        turns = inp.start_turns
        binary: dict[str, Any] = {}
        # A step that makes no call (a resume reaching the breakpoint) still
        # ends; this bounds the loop even if every step did that.
        for _ in range(2 * inp.max_turns):
            if turns >= inp.max_turns:
                break
            seg: SegmentResult = await workflow.execute_activity_method(
                CrewActivities.run_crew_segment,
                CrewSegmentInput(
                    run=inp.run,
                    thread_id=inp.thread_id,
                    resume_value=resume,
                    turn_budget=1,
                    segment_seq=turns,
                    max_cost_usd=inp.max_cost_usd,
                    # C3: an argument only, so replay does not compare it.
                    member=member.model_copy(update={"last_step": turns + 1 >= inp.max_turns}),
                ),
                start_to_close_timeout=_STEP_TIMEOUT,
                heartbeat_timeout=_STEP_HEARTBEAT,
                retry_policy=_SEGMENT_RETRY,
                # O18: steps are spread across workspaces by the queue's
                # fairness, not held to a per-worker cap (as `run_tool`, O13).
                priority=Priority(fairness_key=inp.run.workspace_id),
            )
            turns += seg.turns_used
            binary.update({name: ref.model_dump(mode="json") for name, ref in seg.binary.items()})
            if seg.member_events is not None:
                member = member.model_copy(
                    update={
                        "events_shown": seg.member_events.get("shown", 0),
                        "events_hidden": seg.member_events.get("hidden", 0),
                    }
                )
            resume = None
            if seg.budget_exceeded:
                return {"ok": False, "stop": "budget_exceeded", "binary": binary}
            if seg.cost_capped:
                return {"ok": False, "stop": "cost_capped", "binary": binary}
            if seg.kind == "final_answer":
                reply: dict[str, Any] = {
                    "ok": True,
                    "read_untrusted": seg.read_untrusted,
                    "binary": binary,
                }
                if seg.answer_ref:
                    reply["reply_ref"] = seg.answer_ref
                else:
                    reply["reply"] = seg.answer or ""
                return reply
            if seg.kind == "tool_calls":
                resume = await self._calls(inp, seg, turns)
            elif seg.kind == "code_run":
                resume = await self._code_run(inp, seg.code_run or {}, turns)
            elif seg.kind == "awaiting_human":
                return {
                    "ok": False,
                    "awaiting": {
                        "kind": seg.human_kind or "input",
                        "prompt": seg.prompt or "",
                        "pending_tool": seg.pending_tool,
                    },
                    "turns": turns,
                    "member": member.model_dump(mode="json"),
                    "binary": binary,
                }
            # "turn_budget": a step boundary; the next step goes on.
        return {
            "ok": False,
            "error": (
                f"{member.name} failed: it stopped at the {inp.max_turns}-turn limit"
                " before it answered. No result came back."
            ),
            "binary": binary,
        }

    async def _calls(self, inp: CrewMemberInput, seg: SegmentResult, turns: int) -> dict[str, Any]:
        """The member's parked calls of one step, each its own activity, and
        `{interrupt id: result}` for the one resume (S1, S3). A member has no
        `task` or `run_pipeline` (depth 1, §5.1), so only tools and code."""
        tools = [call for call in seg.tool_calls if call.get("kind") == "tool"]
        answers: dict[str, Any] = {}
        if tools:
            results = await asyncio.gather(
                *(_run_parked_tool(inp.run, call.get("tool") or {}) for call in tools)
            )
            answers.update(zip((str(call["id"]) for call in tools), results, strict=True))
        for call in seg.tool_calls:
            if call.get("kind") == "code_run":
                answers[str(call["id"])] = await self._code_run(
                    inp, call.get("code_run") or {}, turns
                )
            elif call.get("kind") != "tool":
                message = f"A crew member cannot make a {call.get('kind')} call."
                raise ApplicationError(
                    message, RunError.of("platform.unexpected", message), non_retryable=True
                )
        return answers

    async def _code_run(
        self, inp: CrewMemberInput, call: dict[str, Any], turns: int
    ) -> dict[str, Any]:
        """CE15 for a member: its own cap, and an ordinal under its delegation."""
        self._code_runs += 1
        if self._code_runs > CODE_RUN_MAX_CALLS:
            return {
                "ok": False,
                "error": f"code_run is limited to {CODE_RUN_MAX_CALLS} calls per turn.",
            }
        member = inp.member
        ordinal = f"m{member.lead_turn}.{member.call_id}.{turns}.{self._code_runs}"
        return await _run_code_call(inp.run, call, ordinal, member)


def _member_run(inp: CrewRunInput) -> CrewRunInput:
    """S4b: the lead's run as a member's child sees it. Nothing to claim or
    retry, no resume of the lead's, and the turn count is the member's own."""
    return inp.model_copy(
        update={
            "input_message_id": None,
            "retry_message_id": None,
            "resume_value": None,
            "start_turns": 0,
            "carried_binary": {},
        }
    )


def _may_roll_over(turns: int, crew: CrewSpec) -> bool:
    """§6.4 Continue-As-New, but only while turns remain: a run rolled over
    with its turns spent would leave the loop at once, without what this one
    knew (`last_said`). Asked of the patch only where the answer differs.

    Step mode (S4) also rolls over when Temporal suggests it: a run makes
    many short activities, so its history can outgrow Temporal's limit
    well before 40 turns. Every caller asks between steps, with no activity
    or child workflow still running."""
    if turns < crew.max_iterations and workflow.info().is_continue_as_new_suggested():
        return True
    if turns < _CONTINUE_AS_NEW_TURNS:
        return False
    if turns < crew.max_iterations:
        return True
    return not workflow.patched(_CREW_TURN_LIMIT_PATCH)


@workflow.defn
class CrewWorkflow:
    """§6.4 — the normative pseudocode, implemented exactly.

    The workflow only meters segments and parks on human input; every turn
    of the Think→Act→Observe loop runs inside `run_crew_segment` on the
    deepagents harness (checkpoint-resume makes the 3x retry safe, §6.4.1).
    Continue-As-New at 40 turns keeps history bounded regardless of
    `max_iterations`.
    """

    @workflow.init
    def __init__(self, inp: CrewRunInput) -> None:
        self._inbox: list[HumanMessage] = []
        # Chat midturn message B3: each inbox entry's `conversation_messages`
        # id — the update id for `send_human_input`, None for a signal.
        self._inbox_ids: list[str | None] = []
        # True only while the crew is parked waiting on a person: one of the
        # two states in which `send_human_input` takes a message.
        self._parked = False
        # O9 (design §4.1): the other — a turn started by Update-with-Start,
        # before it has its first message. Read from the input here, because
        # that Update is applied before `run` executes a line. A turn started
        # the old way (`resume_value`, or a Continue-As-New) has its input.
        self._first_input_open = (
            inp.input_message_id is not None
            and inp.resume_value is None
            and inp.start_turns == 0
            and not inp.nested
        )
        # T2.1: see `PipelineWorkflow._finalized`.
        self._finalized = False
        # CE15: `code_run` calls since the last human reply (capped), and in
        # this execution (keys each call's step row).
        self._code_runs = 0
        self._code_run_seq = 0
        # S4b: binary refs a member's tools wrote in its child, for the run's
        # output item. Taken by the step loop after each `tool_calls` step.
        self._member_binary: dict[str, BinaryRef] = {}
        # S4b-3: members ask a person one at a time (one inbox).
        self._human_gate = asyncio.Lock()

    @workflow.signal
    def human_input(self, msg: HumanMessage) -> None:
        self._inbox.append(msg)
        self._inbox_ids.append(None)

    @workflow.update(name=SEND_HUMAN_INPUT_UPDATE)
    def send_human_input(self, msg: HumanMessage) -> None:
        """Chat midturn message B3 (design §4): a message routing offers this
        turn. Accepted only while parked, so it answers the question the crew
        is waiting on; it adds no commands, so it needs no patch."""
        info = workflow.current_update_info()
        self._inbox.append(msg)
        self._inbox_ids.append(info.id if info is not None else None)

    @send_human_input.validator
    def _accept_only_while_waiting(self, msg: HumanMessage) -> None:
        """Mid-segment or closing, the crew has nowhere to put a message: say
        so, and routing queues it as the next turn instead."""
        waiting = self._parked or self._first_input_open
        if not waiting or self._inbox:
            raise ApplicationError("the crew is not waiting for a reply", type=CONVERSATION_BUSY)

    async def _finalize(self, fin: FinalizeRunInput, conversation_id: str) -> RunOutput:
        output = await workflow.execute_activity_method(
            PipelineActivities.finalize_run,
            fin,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        self._finalized = True
        pointer = FinalizeConversationInput(
            workspace_id=fin.run.workspace_id,
            conversation_id=conversation_id,
            workflow_id=workflow.info().workflow_id,
        )
        if workflow.patched(_CREW_ADVANCE_PATCH):
            # Chat midturn message B3: start the next queued turn, or clear
            # the pointer when nothing waits. Every ending comes through here
            # — a failed or stopped turn doesn't take the next one with it.
            await workflow.execute_activity_method(
                CrewActivities.advance_conversation,
                pointer,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            return output
        # §6.9 finalize_conversation: clear the routing pointer so the next
        # message starts a fresh workflow instead of signaling a finished one
        # (the stale-pointer fallback covers the gap either way).
        await workflow.execute_activity_method(
            CrewActivities.finalize_conversation,
            pointer,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        return output

    async def _finish(
        self,
        inp: CrewRunInput,
        run: RunInput,
        status: RunStatus,
        *,
        cancel_reason: str | None = None,
        answer: str | None = None,
        binary: dict[str, BinaryRef] | None = None,
        structured: dict[str, Any] | None = None,
        citations: list[dict[str, Any]] | None = None,
    ) -> RunOutput:
        """Terminal path (§6.4). A nested crew-as-node (P4.10b) shares the
        parent run row and has a synthetic thread, so it records no terminal
        status or conversation pointer — it returns the outcome (with the
        final answer and any P14 T6 binary refs) for the parent pipeline to
        persist as the node output.

        Only the success and cancel endings come through here; a failure goes
        through `_fail_terminally`, which has a classified `RunError` to carry
        (T2.2). `cancel_reason` is prose because a cancel is not a fault."""
        if inp.nested:
            return RunOutput(
                run_id=inp.run_id,
                status=status,
                error=cancel_reason,
                answer=answer,
                binary=binary or {},
                structured=structured,
            )
        output = await self._finalize(
            # A7: the answer rides into finalize so it is kept as the run's
            # output. Activity input only — the command sequence is unchanged,
            # so a history recorded before this replays as it was.
            FinalizeRunInput(
                run=run,
                status=status,
                cancel_reason=cancel_reason,
                answer=answer,
                structured=structured,
                # 5.7: activity input only, like `answer` (A7).
                citations=citations or None,
            ),
            inp.conversation_id,
        )
        # P6.4 per-end-user memory: on a successful chat run with a resolved
        # end user, extract durable facts into scope=user memory. This check
        # is a cheap deterministic pre-filter on payload fields; the
        # authoritative memory_mode gate lives in the runner (P6.5), which
        # resolves the crew config from the flow coordinates carried below.
        # It runs after finalize and is best-effort in the activity, so it
        # never affects the run's outcome.
        if status == "succeeded" and inp.end_user_id:
            try:
                await workflow.execute_activity_method(
                    CrewActivities.extract_user_memory,
                    ExtractUserMemoryInput(
                        workspace_id=inp.workspace_id,
                        conversation_id=inp.conversation_id,
                        end_user_id=inp.end_user_id,
                        run_id=inp.run_id,
                        flow_id=inp.flow_id,
                        flow_version=inp.flow_version,
                    ),
                    start_to_close_timeout=_MEMORY_TIMEOUT,
                    retry_policy=_MEMORY_RETRY,
                )
            except ActivityError:
                # Extraction is best-effort and runs after the run is already
                # terminal; a timeout/exhaustion must not fail the workflow.
                workflow.logger.warning("memory extraction activity failed", exc_info=True)
        return output.model_copy(update={"answer": answer})

    async def _run_pipeline_child(self, inp: CrewRunInput, plan: PipelineCallPlan) -> RunOutput:
        """P4.10c pipeline-as-tool: run the referenced pipeline as a child
        workflow sharing this run's row (prefixed steps). A child failure
        comes back as `failed` so the tool tells the agent instead of
        crashing the crew."""
        try:
            return await workflow.execute_child_workflow(
                PipelineWorkflow.run,
                RunInput(
                    run_id=inp.run_id,
                    flow_id=plan.flow_id,
                    flow_version=plan.flow_version,
                    workspace_id=inp.workspace_id,
                    step_prefix=plan.step_prefix,
                    simulate=inp.simulate,  # P7.4: the whole run tree simulates
                ),
                id=f"run-{inp.run_id}-{plan.step_prefix}",
                task_queue=plan.task_queue,
            )
        except ChildWorkflowError as error:
            return RunOutput(run_id=inp.run_id, status="failed", error=str(error.cause or error))

    @workflow.run
    async def run(self, inp: CrewRunInput) -> RunOutput:
        """T2.1 outer catch-all — the `load_crew` gap, closed.

        The inner per-segment handler finalizes what it sees (and fires the
        P9.2 error flow with node context). It never saw `load_crew`, the
        park/resume activities, or `_finish` itself: a failure there left the
        run row non-terminal forever, with nothing in the workspace at all.
        """
        try:
            return await self._execute(inp)
        except Exception as error:
            # A Stop that lands while an activity is in flight reaches here as
            # that activity's `ActivityError(cause=CancelledError)`, not as a
            # bare cancel — and was finalized `failed` as an internal error.
            # A chat crew's park is a DB call since B3, so a Stop now often
            # lands in one.
            if not is_cancelled_exception(error):
                return await self._fail_terminally(inp, error)
            await self._finalize_cancelled(inp)
            raise
        except asyncio.CancelledError:
            await self._finalize_cancelled(inp)
            raise  # Temporal's own control flow, never a tenant fault

    async def _finalize_cancelled(self, inp: CrewRunInput) -> None:
        """See `PipelineWorkflow.run`'s matching catch: a user-initiated
        cancel must still finalize the run row, not just unwind the workflow.
        A nested crew shares the parent's run row and reports upward instead
        — same rule `_fail_terminally` already follows."""
        if not inp.nested and not self._finalized:
            run = RunInput(
                run_id=inp.run_id,
                flow_id=inp.flow_id,
                flow_version=inp.flow_version,
                workspace_id=inp.workspace_id,
                step_prefix=inp.step_prefix,
            )
            await asyncio.shield(
                self._finalize(FinalizeRunInput(run=run, status="cancelled"), inp.conversation_id)
            )

    async def _fail_terminally(self, inp: CrewRunInput, error: Exception) -> RunOutput:
        """Terminalize, then decide whether the workflow itself failed (D-E9).

        A nested crew shares the parent's run row, so it only reports the
        outcome upward — the parent owns the lifecycle, exactly as `_finish`
        already does for the success path.
        """
        err = _run_error(error)
        if not inp.nested and not self._finalized:
            run = RunInput(
                run_id=inp.run_id,
                flow_id=inp.flow_id,
                flow_version=inp.flow_version,
                workspace_id=inp.workspace_id,
                step_prefix=inp.step_prefix,
            )
            try:
                await self._finalize(
                    FinalizeRunInput(run=run, status="failed", error=err),
                    inp.conversation_id,
                )
            except Exception:
                workflow.logger.warning(
                    "could not finalize crew run %s as failed (ref=%s)",
                    inp.run_id,
                    err.ref,
                    exc_info=True,
                )
        if _is_tenant_fault(err):
            return RunOutput(run_id=inp.run_id, status="failed", error=err.message, run_error=err)
        raise error

    async def _execute(self, inp: CrewRunInput) -> RunOutput:
        # finalize_run takes the plain §6.2 run coordinates.
        run = RunInput(
            run_id=inp.run_id,
            flow_id=inp.flow_id,
            flow_version=inp.flow_version,
            workspace_id=inp.workspace_id,
            step_prefix=inp.step_prefix,
        )
        crew = await workflow.execute_activity_method(
            CrewActivities.load_crew,
            inp,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_TRANSIENT_RETRY,  # a crew load is a DB read
        )
        turns, resume = inp.start_turns, inp.resume_value  # set on Continue-As-New
        if self._first_input_open:
            # O9: the Update-with-Start that opened this turn carries its
            # message. Postgres always has it too, so a lost Update costs
            # `_FIRST_INPUT_WAIT`, never the turn.
            with contextlib.suppress(TimeoutError):  # the builtin, as below
                await workflow.wait_condition(lambda: bool(self._inbox), timeout=_FIRST_INPUT_WAIT)
            self._first_input_open = False
            if self._inbox:
                self._inbox_ids.pop(0)
                resume = self._inbox.pop(0).resume_payload()
            else:
                taken = await workflow.execute_activity_method(
                    CrewActivities.take_turn_input,
                    TakeTurnInputInput(run=inp),
                    start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
                if taken is None:
                    return await self._finish(inp, run, "cancelled", cancel_reason="superseded")
                resume = taken.resume_payload()
        answer: str | None = None
        citations: list[dict[str, Any]] = []
        structured: dict[str, Any] | None = None  # CE14
        answered = False
        # What the lead last said in a segment that ran out of turns — the
        # answer when `on_max_iterations` is "return_last".
        last_said: str | None = None
        # P14 T6/F1: refs accumulate across every segment (a tool may emit
        # binary in a segment that then parks or rolls the turn budget) and
        # across Continue-As-New (via `carried_binary`), so the crew node's
        # output item carries the full set — not just the last generation's.
        binary: dict[str, BinaryRef] = dict(inp.carried_binary)
        workflow.deprecate_patch(_CREW_STEP_MODE_PATCH)
        while turns < crew.max_iterations:
            segment_input = CrewSegmentInput(
                run=inp,
                thread_id=inp.conversation_id,
                resume_value=resume,
                turn_budget=min(
                    crew.segment_max_turns,  # default 10
                    crew.max_iterations - turns,
                ),
                segment_seq=turns,  # deterministic usage-step key (P4.9)
                max_cost_usd=crew.max_cost_usd,
            )
            try:
                seg: SegmentResult = await workflow.execute_activity_method(
                    CrewActivities.run_crew_segment,
                    segment_input,
                    start_to_close_timeout=_STEP_TIMEOUT,
                    heartbeat_timeout=_STEP_HEARTBEAT,
                    retry_policy=_SEGMENT_RETRY,
                    # O18: a step's workspace fairness.
                    priority=Priority(fairness_key=inp.workspace_id),
                )
            except ActivityError as error:
                if is_cancelled_exception(error):
                    raise  # a Stop, not a failed segment: `run` finalizes it
                cause = error.cause
                if isinstance(cause, ActivityTimeoutError) and cause.last_heartbeat_details:
                    # Crew segment resilience A3: the final attempt died with
                    # its spend unrecorded; its last heartbeat carried it. No
                    # patch marker: no earlier history has heartbeat details.
                    await workflow.execute_activity_method(
                        CrewActivities.record_segment_usage,
                        RecordSegmentUsageInput(
                            segment=segment_input, details=list(cause.last_heartbeat_details)
                        ),
                        start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                        retry_policy=_HOUSEKEEPING_RETRY,
                    )
                if not inp.nested:  # nested: let the parent finalize the shared run
                    await self._finalize(
                        FinalizeRunInput(run=run, status="failed", error=_run_error(error)),
                        inp.conversation_id,
                    )
                    await _start_error_flow(
                        run,
                        crew.error_flow_id,
                        failed_node_id=None,
                        message=_error_message(error),
                    )
                raise
            if inp.input_message_id is not None:
                # The first segment claimed the message (B3); later segments
                # and a Continue-As-New have nothing left to claim.
                inp = inp.model_copy(update={"input_message_id": None})
            if seg.superseded:
                return await self._finish(inp, run, "cancelled", cancel_reason="superseded")
            turns += seg.turns_used
            binary.update(seg.binary)  # F1: keep refs from non-final segments too
            if seg.kind == "turn_budget" and seg.answer:
                last_said = seg.answer
            resume = None
            if seg.budget_exceeded:
                # P4.9 kill-switch: cancel at the segment boundary — never
                # start another segment once the workspace budget is spent.
                return await self._finish(inp, run, "cancelled", cancel_reason="budget_exceeded")
            if seg.cost_capped:
                # CE13: the author's own limit for one run, so a classified
                # tenant error rather than a cancel — and never retried. The
                # trace and usage rows the run wrote stay; a nested crew
                # reports it upward as a failed step (`_fail_terminally`).
                message = f"Stopped at the ${crew.max_cost_usd or 0:,.2f} cost limit for one run."
                raise ApplicationError(
                    message, RunError.of("workflow.cost_limit", message), non_retryable=True
                )
            if seg.kind == "final_answer":
                answer = seg.answer
                citations = seg.citations
                structured = seg.structured
                answered = True
                break
            if seg.kind == "pipeline_call":
                # P4.10c: the lead agent called `run_pipeline`. Run the child
                # pipeline (shared run, prefixed steps) and resume the parked
                # segment with its result — or an error for the agent to react.
                outcome = await self._pipeline_call_resume(inp, run, seg.pipeline_call or {}, turns)
                if isinstance(outcome, RunOutput):  # nested budget cancel propagated up
                    return outcome
                resume = outcome
                if _may_roll_over(turns, crew):
                    workflow.continue_as_new(inp.next_segment(turns, resume, binary))
                continue
            if seg.kind == "tool_calls":
                # Phase H S1: the lead paused on several calls in one turn.
                # Run each, then resume the thread once with all the results.
                outcome = await self._tool_calls_resume(inp, run, seg, turns, crew)
                if isinstance(outcome, RunOutput):  # nested budget cancel propagated up
                    return outcome
                resume = outcome
                binary.update(self._member_binary)  # S4b: refs a member's tools wrote
                self._member_binary = {}
                if _may_roll_over(turns, crew):
                    workflow.continue_as_new(inp.next_segment(turns, resume, binary))
                continue
            if seg.kind == "code_run":
                # CE15: the agent called `code_run`. It runs on engine-workers
                # (`tq-default`), never in the ai-worker that ran the segment.
                resume = await self._code_run_resume(inp, seg.code_run or {}, turns)
                if _may_roll_over(turns, crew):
                    workflow.continue_as_new(inp.next_segment(turns, resume, binary))
                continue
            if seg.kind == "awaiting_human":
                resume = await self._wait_for_human(
                    inp, crew, seg.human_kind or "input", seg.prompt or "", seg.pending_tool
                )
            # seg.kind == "turn_budget": loop continues with a fresh segment
            if _may_roll_over(turns, crew):
                workflow.continue_as_new(inp.next_segment(turns, resume, binary))
        if not answered and workflow.patched(_CREW_TURN_LIMIT_PATCH):
            # Every turn used, no answer. Failing is the default: finishing
            # "succeeded" with nothing to show is how a looping crew used to
            # pass for a working one.
            if crew.on_max_iterations == "fail":
                message = (
                    f"Stopped at the {crew.max_iterations}-turn limit for one run"
                    " before the crew answered."
                )
                raise ApplicationError(
                    message, RunError.of("workflow.turn_limit", message), non_retryable=True
                )
            answer = last_said or None
        if answer:
            # P7.1 async guardrail tier (WS4): judge the final answer off the
            # hot path — it already streamed to the user during the segment.
            # Best-effort; a no-op unless a gateway and async detectors are
            # wired. Inline-tier checks ran per model call in the harness
            # middleware.
            await _run_async_guardrails(
                AsyncGuardrailInput(run=run, text=answer, citations=citations)
            )
        return await self._finish(
            inp,
            run,
            "succeeded",
            answer=answer,
            binary=binary,
            structured=structured,
            citations=citations,
        )

    async def _wait_for_human(
        self,
        inp: CrewRunInput,
        crew: CrewSpec,
        kind: HumanKind,
        prompt: str,
        pending_tool: dict[str, Any] | None,
    ) -> Any:
        """§6.8: park the run on a question or an approval, the lead's or (S4b)
        a member's, and return what the waiting agent resumes with: the
        person's reply, or the timeout's answer (an approval is rejected,
        never approved). The conversation has one inbox, so the caller asks
        one question at a time."""
        # P4.10b: a crew running as a pipeline node has no conversation
        # to answer on, so the wait has to be made legible on the run
        # itself — `awaiting_human` status and an event naming *this*
        # execution. A no-op for a top-level (chat) crew.
        claimed = await workflow.execute_activity_method(
            CrewActivities.park_crew_for_human,
            ParkCrewForHumanInput(
                run=inp,
                workflow_id=workflow.info().workflow_id,
                kind=kind,
                prompt=prompt,
                pending_tool=pending_tool,
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        if claimed is not None:
            # B3: the person already answered — the message waiting in
            # the queue is the reply, so the wait below returns at once.
            self._inbox.append(claimed.message)
            self._inbox_ids.append(claimed.message_id)
        self._parked = True
        try:
            # Parked: zero compute until the signal or the timeout.
            await workflow.wait_condition(
                lambda: bool(self._inbox),
                timeout=timedelta(seconds=crew.human_input_timeout_s),
            )
            got = True
        except TimeoutError:
            got = False
        finally:
            self._parked = False
        await workflow.execute_activity_method(
            CrewActivities.resume_crew_from_human,
            ResumeCrewFromHumanInput(
                run=inp,
                timed_out=not got,
                message_id=self._inbox_ids[0] if got else None,
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        self._code_runs = 0  # a human turn resets the code_run cap
        if got:
            self._inbox_ids.pop(0)
            return self._inbox.pop(0).resume_payload()
        if kind == "approval":
            # §6.8 human_input_timeout policy: an approval gate is
            # never auto-approved — timing out rejects the tool call.
            return {"decision": "reject", "message": crew.timeout_default}
        if crew.on_human_timeout == "fail":
            message = "Nobody replied to the crew's question in time, so the run stopped."
            raise ApplicationError(
                message, RunError.of("workflow.human_timeout", message), non_retryable=True
            )
        return crew.timeout_default

    async def _tool_calls_resume(
        self,
        inp: CrewRunInput,
        run: RunInput,
        seg: SegmentResult,
        turns: int,
        crew: CrewSpec,
    ) -> "dict[str, Any] | RunOutput":
        """Phase H S1: run every call a `tool_calls` segment parked on, in
        order, and return `{interrupt id: result}` for the one resume. The
        calls share a turn count, so each pipeline call takes the ordinal
        `<turns>-<n>` to keep its child's step prefix and workflow id unique.
        A nested budget cancel returns a `RunOutput` for the caller."""
        answers: dict[str, Any] = {}
        # S3: the step's parked tools run at once, each its own activity.
        # S4b: so do its delegations, each its own child, at most
        # `max_parallel_members` at a time.
        tools = [call for call in seg.tool_calls if call.get("kind") == "tool"]
        delegates = [call for call in seg.tool_calls if call.get("kind") == "delegate"]
        gate = asyncio.Semaphore(crew.max_parallel_members)
        if tools or delegates:
            results = await asyncio.gather(
                *(self._run_tool(inp, call.get("tool") or {}) for call in tools),
                *(
                    self._run_member(inp, call.get("delegate") or {}, turns, crew, gate)
                    for call in delegates
                ),
            )
            answers.update(
                zip((str(call["id"]) for call in (*tools, *delegates)), results, strict=True)
            )
        for answer in answers.values():
            stop = answer.get("stop") if isinstance(answer, dict) else None
            if stop == "budget_exceeded":
                return await self._finish(inp, run, "cancelled", cancel_reason="budget_exceeded")
            if stop == "cost_capped":
                message = f"Stopped at the ${crew.max_cost_usd or 0:,.2f} cost limit for one run."
                raise ApplicationError(
                    message, RunError.of("workflow.cost_limit", message), non_retryable=True
                )
        for index, call in enumerate(seg.tool_calls):
            if call.get("kind") in ("tool", "delegate"):
                continue
            if call.get("kind") == "pipeline_call":
                outcome = await self._pipeline_call_resume(
                    inp, run, call.get("pipeline_call") or {}, f"{turns}-{index}"
                )
                if isinstance(outcome, RunOutput):
                    return outcome
                answers[str(call["id"])] = outcome
            else:
                answers[str(call["id"])] = await self._code_run_resume(
                    inp, call.get("code_run") or {}, turns
                )
        return answers

    async def _run_tool(self, inp: CrewRunInput, tool: dict[str, Any]) -> dict[str, Any]:
        """Crew step mode S3: one parked tool call (`_run_parked_tool`)."""
        return await _run_parked_tool(inp, tool)

    async def _run_member(
        self,
        inp: CrewRunInput,
        delegate: dict[str, Any],
        turns: int,
        crew: CrewSpec,
        gate: asyncio.Semaphore,
    ) -> dict[str, Any]:
        """Crew step mode S4b: one delegation as a `CrewMemberWorkflow` child,
        once `gate` lets it start, and what the lead's `task` resumes with.

        The id is the run's workflow id plus the delegation (the lead's turn
        and call id), so a replay starts no second child. The member's thread
        sits under the conversation's, where a privacy erase finds it. A Stop
        cancels the run, and with it every child (`REQUEST_CANCEL`).

        A child that failed for good is the lead's result to read when the
        cause is an outage, a timeout or our own bug (R2), as on the
        in-process path. A tenant's configuration fault still ends the turn."""
        name = str(delegate.get("member", ""))
        call_id = str(delegate.get("call_id", ""))
        step = MemberStep(
            name=name, call_id=call_id, brief=str(delegate.get("brief", "")), lead_turn=turns
        )
        child_id = f"{workflow.info().workflow_id}:m:{turns}:{call_id}"
        start_turns, resume, generation = 0, None, 0
        async with gate:
            while True:
                try:
                    reply: dict[str, Any] = await workflow.execute_child_workflow(
                        CrewMemberWorkflow.run,
                        CrewMemberInput(
                            run=_member_run(inp),
                            member=step,
                            thread_id=f"{inp.conversation_id}/m/{inp.run_id}/{turns}/{call_id}",
                            # C3: the delegation's own limit; None in a
                            # history from before it, so the crew's.
                            max_turns=crew.member_max_turns or crew.max_iterations,
                            max_cost_usd=crew.max_cost_usd,
                            start_turns=start_turns,
                            resume_value=resume,
                        ),
                        # S4b-3: each wait on a person starts a new generation.
                        id=f"{child_id}:{generation}" if generation else child_id,
                        parent_close_policy=workflow.ParentClosePolicy.REQUEST_CANCEL,
                    )
                except ChildWorkflowError as error:
                    if is_cancelled_exception(error):
                        raise
                    failure = _run_error(error)
                    if failure.category not in _TOOL_FAILURE_IS_A_RESULT:
                        raise
                    sentence = failure.message.rstrip(".")
                    # `failed`: the lead reads an error result with the code
                    # and ref, as `ToolFailureMiddleware` gave one in process.
                    return {
                        "ok": False,
                        "failed": True,
                        "error": f"{name} failed: {sentence}. No result came back.",
                        "code": failure.code,
                        "ref": failure.ref,
                    }
                binary = reply.pop("binary", None) or {}
                self._member_binary.update(
                    {key: BinaryRef.model_validate(ref) for key, ref in binary.items()}
                )
                waiting = reply.pop("awaiting", None)
                if waiting is None:
                    return reply
                # The member's question, asked in the conversation as the
                # lead's would be. One at a time: the conversation has one
                # inbox, and a reply answers the question it was asked.
                async with self._human_gate:
                    resume = await self._wait_for_human(
                        inp,
                        crew,
                        waiting.get("kind") or "input",
                        str(waiting.get("prompt") or ""),
                        waiting.get("pending_tool"),
                    )
                step = MemberStep.model_validate(reply["member"])
                start_turns = int(reply.get("turns") or 0)
                generation += 1

    async def _code_run_resume(
        self, inp: CrewRunInput, call: dict[str, Any], turns: int
    ) -> dict[str, Any]:
        """CE15: run one `code_run` call and return what the parked segment
        resumes with. Past the per-turn cap the agent is told so instead."""
        self._code_run_seq += 1
        self._code_runs += 1
        if self._code_runs > CODE_RUN_MAX_CALLS:
            return {
                "ok": False,
                "error": f"code_run is limited to {CODE_RUN_MAX_CALLS} calls per turn.",
            }
        return await _run_code_call(inp, call, f"{turns}.{self._code_run_seq}")

    async def _pipeline_call_resume(
        self, inp: CrewRunInput, run: RunInput, call: dict[str, Any], ordinal: int | str
    ) -> "dict[str, Any] | RunOutput":
        """P4.10c: run one `run_pipeline` call and return the value the parked
        segment resumes with — `{"output": [...]}` on success, `{"error": …}`
        when the flow is unpublished, the call fails, or the depth cap is hit.
        A nested budget cancel returns a `RunOutput` for the caller to
        propagate up instead of a resume value."""
        if inp.step_prefix.count(".") >= MAX_NESTING_DEPTH:
            return {"error": f"max nesting depth {MAX_NESTING_DEPTH} exceeded"}
        plan: PipelineCallPlan = await workflow.execute_activity_method(
            CrewActivities.prepare_pipeline_call,
            PreparePipelineCallInput(
                run=inp,
                ordinal=ordinal,
                flow_id=str(call.get("flow_id", "")),
                input=call.get("input"),
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        if plan.error is not None:
            return {"error": plan.error}
        child = await self._run_pipeline_child(inp, plan)
        if child.status == "cancelled" and child.error == "budget_exceeded":
            return await self._finish(inp, run, "cancelled", cancel_reason="budget_exceeded")
        if child.status == "failed":
            return {"error": child.error or "pipeline call failed"}
        result: PipelineCallResult = await workflow.execute_activity_method(
            CrewActivities.collect_pipeline_call,
            CollectPipelineCallInput(run=inp, call=plan),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        return {"output": result.output}


@workflow.defn
class KbIngestWorkflow:
    """P6.1 durable KB document ingestion (tamtree-system namespace). Flips the
    document to `ingesting`, runs the heavy fetch → parse → chunk → embed →
    upsert pipeline (retried, heartbeated), and records the terminal status
    (`ready` + chunk_count, or `error`) so the KB UI reflects progress even
    across worker restarts. Ingestion shares no run row with the run engine —
    it is system work, not a user run.

    Knowledge indexing 1.2: one run per document at a time, under
    `ingest_workflow_id`. A re-ingest asked for while a pass is in flight is
    `KB_INGEST_RERUN_SIGNAL`, and the pass that receives it goes round again
    before recording anything, so the document ends with the newest content and
    one set of chunks rather than two racing writers."""

    def __init__(self) -> None:
        self._rerun = False

    @workflow.signal(name=KB_INGEST_RERUN_SIGNAL)
    def request_rerun(self) -> None:
        self._rerun = True

    def _take_rerun(self) -> bool:
        asked, self._rerun = self._rerun, False
        return asked

    @workflow.run
    async def run(self, inp: KbIngestInput) -> IngestResult:
        while True:
            result = await self._pass(inp)
            if result is not None:
                return result

    async def _pass(self, inp: KbIngestInput) -> IngestResult | None:
        """One prepare → ingest → record pass. `None` means a rerun was asked
        for while it ran, so its outcome is not recorded and the caller loops."""
        plan = await workflow.execute_activity_method(
            KbIngestActivities.prepare_ingest,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        try:
            result: IngestResult = await workflow.execute_activity_method(
                KbIngestActivities.run_ingest,
                plan,
                start_to_close_timeout=_INGEST_TIMEOUT,
                heartbeat_timeout=_INGEST_HEARTBEAT,
                retry_policy=_INGEST_RETRY,
            )
        except ActivityError as error:
            if self._take_rerun():
                return None
            await workflow.execute_activity_method(
                KbIngestActivities.fail_ingest,
                KbIngestFail(
                    workspace_id=inp.workspace_id,
                    document_id=inp.document_id,
                    error=_ingest_error_message(error, plan),
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            if workflow.patched("kb-rebuild-advance"):
                await self._advance_rebuild(inp)
            raise
        if self._take_rerun():
            return None
        await workflow.execute_activity_method(
            KbIngestActivities.complete_ingest,
            KbIngestComplete(
                workspace_id=inp.workspace_id,
                document_id=inp.document_id,
                chunk_count=result.chunk_count,
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        if workflow.patched("kb-ingest-children"):
            await self._ingest_children(inp)
        if workflow.patched("kb-rebuild-advance"):
            await self._advance_rebuild(inp)
        return result

    async def _advance_rebuild(self, inp: KbIngestInput) -> None:
        """Knowledge indexing 2.3: this document's ingest has ended, so its
        knowledge base's rebuild may be done. The activity swaps if it is,
        and names any document to read again (the catch-up), started here
        like a discovered child. A failure is not this document's: the sweep
        advances the rebuild again within five minutes."""
        try:
            restart: list[str] = await workflow.execute_activity_method(
                KbIngestActivities.advance_rebuild,
                inp,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError:
            return
        for document_id in restart:
            with contextlib.suppress(WorkflowAlreadyStartedError):
                await workflow.start_child_workflow(
                    KbIngestWorkflow.run,
                    KbIngestInput(workspace_id=inp.workspace_id, document_id=document_id),
                    id=ingest_workflow_id(document_id),
                    task_queue=TQ_HEAVY,
                    parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                )

    async def _ingest_children(self, inp: KbIngestInput) -> None:
        """Knowledge indexing 1.3: start the ingest of everything this document
        discovered (a crawl's pages, a folder's files). Before this, children
        were only inserted, and ran only through the sync sweep — which skips
        `manual`, the default — or a manual Sync or Re-index.

        Abandoned children under their own one ingest id: each owns its status
        and retries, and a child already being ingested refuses the start.
        Bounded by the source's own limit on what it discovers (a crawl's page
        limit), and in flight by the worker's activity slots."""
        children: list[str] = await workflow.execute_activity_method(
            KbIngestActivities.pending_children,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        for child in children:
            with contextlib.suppress(WorkflowAlreadyStartedError):
                await workflow.start_child_workflow(
                    KbIngestWorkflow.run,
                    KbIngestInput(workspace_id=inp.workspace_id, document_id=child),
                    id=ingest_workflow_id(child),
                    task_queue=TQ_HEAVY,
                    parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                )


@workflow.defn
class KbStrandedSweepWorkflow:
    """Knowledge indexing 1.4 (tamtree-system): every 5 minutes, start again
    the documents left `pending` or `ingesting` — an API start that failed
    after its row committed, a worker that died mid-pass, a queue nobody
    polled. Nothing a user has to notice and click.

    Each is started under its one ingest id (1.2), so a document whose ingest
    is genuinely alive — queued for a worker that is coming back, or simply
    slow — refuses the start, and the refusal is suppressed. That is the
    liveness check: no query of Temporal from here, and no reset of a row that
    something is still working on. Children are abandoned, as in
    `KbSyncSweepWorkflow`."""

    @workflow.run
    async def run(self, inp: KbStrandedSweepInput) -> KbStrandedSweepResult:
        scan: KbSyncScan = await workflow.execute_activity_method(
            KbIngestActivities.scan_stranded_documents,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        found = started = 0
        for kb in scan.kbs:
            for document_id in kb.document_ids:
                found += 1
                try:
                    await workflow.start_child_workflow(
                        KbIngestWorkflow.run,
                        KbIngestInput(workspace_id=kb.workspace_id, document_id=document_id),
                        id=ingest_workflow_id(document_id),
                        task_queue=TQ_HEAVY,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    )
                except WorkflowAlreadyStartedError:
                    continue  # alive: not stranded after all
                started += 1
        if workflow.patched("kb-rebuild-sweep"):
            # 2.3/2.4: rebuilds whose last advance was lost, and drops to retry.
            rebuilds: KbSyncScan = await workflow.execute_activity_method(
                KbIngestActivities.advance_rebuilds,
                inp,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            for kb in rebuilds.kbs:
                for document_id in kb.document_ids:
                    with contextlib.suppress(WorkflowAlreadyStartedError):
                        await workflow.start_child_workflow(
                            KbIngestWorkflow.run,
                            KbIngestInput(workspace_id=kb.workspace_id, document_id=document_id),
                            id=ingest_workflow_id(document_id),
                            task_queue=TQ_HEAVY,
                            parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                        )
                        started += 1
        return KbStrandedSweepResult(found=found, started=started)


@workflow.defn
class ConversationQueueSweepWorkflow:
    """Chat midturn message B4 (tamtree-system, design §5): every 60 s, start
    the queued chat turns whose own advance was missed, and expire the ones
    that waited past `queue_ttl`. Overlap SKIP, like the other sweeps: the
    next tick re-reads what is still waiting, so a skipped one loses nothing.
    The advance's compare-and-swap makes a tick racing a turn's own ending
    safe."""

    @workflow.run
    async def run(self, inp: ConversationQueueSweepInput) -> ConversationQueueSweepResult:
        return await workflow.execute_activity_method(
            ConversationQueueActivities.sweep_conversation_queues,
            inp,
            start_to_close_timeout=timedelta(minutes=2),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class StrandedRunSweepWorkflow:
    """R1 (architecture review F1, tamtree-system): every 5 minutes, fail the
    `queued` runs whose workflow never started, so their concurrency slots come
    back. Overlap SKIP, like the other sweeps: the next tick re-reads what is
    still stranded."""

    @workflow.run
    async def run(self, inp: StrandedRunSweepInput) -> StrandedRunSweepResult:
        return await workflow.execute_activity_method(
            StrandedRunActivities.sweep_stranded_runs,
            inp,
            start_to_close_timeout=timedelta(minutes=2),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class KbSyncSweepWorkflow:
    """P6.1 (D-K7) scheduled KB re-sync (tamtree-system): every 30 minutes, find
    the knowledge bases whose sync period has elapsed and start one
    `KbIngestWorkflow` per re-fetchable document.

    **One schedule for all knowledge bases, not one Schedule each.** Per-KB
    Temporal Schedules would put a create/update/delete/drift-repair lifecycle
    behind a setting whose finest grain is six hours — real ops surface bought
    for no precision. The sweep is the same shape as
    `PartitionMaintenanceWorkflow`: a system tick, overlap SKIP, an idempotent
    scan.

    **The children are abandoned on purpose.** An ingest is a document's own
    durable unit of work — it owns its status machine and its retries — so it
    must outlive the tick that noticed it was due. `ParentClosePolicy.ABANDON`
    says exactly that, and it is what makes a slow sweep safe to skip.

    Fanning out here rather than inside the scan activity is what keeps the seam
    a *query*: `KbSyncScanner` reads rows and stamps rows, and never needs a
    Temporal client of its own.
    """

    @workflow.run
    async def run(self, inp: KbSyncSweepInput) -> KbSyncSweepResult:
        scan: KbSyncScan = await workflow.execute_activity_method(
            KbIngestActivities.scan_due_kbs,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        started = 0
        for kb in scan.kbs:
            for document_id in kb.document_ids:
                # The document's one ingest id (1.2): a replay re-derives it,
                # and a start refused because an ingest is already running for
                # the document — this tick's, or anyone's — is suppressed, so a
                # worker lost mid-fan-out cannot double-ingest, and a sync never
                # races a user's re-ingest. Patched, so a sweep in flight
                # across the deploy replays with the id it started under.
                child_id = (
                    ingest_workflow_id(document_id)
                    if workflow.patched("kb-ingest-one-id")
                    else f"kb-sync-{document_id}-{workflow.info().run_id}"
                )
                with contextlib.suppress(WorkflowAlreadyStartedError):
                    await workflow.start_child_workflow(
                        KbIngestWorkflow.run,
                        KbIngestInput(workspace_id=kb.workspace_id, document_id=document_id),
                        id=child_id,
                        task_queue=TQ_HEAVY,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    )
                started += 1
        # Stamped last: see `mark_kbs_synced`. A tick that dies here leaves the
        # KBs due, and the content-hash skip makes the repeat nearly free.
        await workflow.execute_activity_method(
            KbIngestActivities.mark_kbs_synced,
            scan,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        return KbSyncSweepResult(knowledge_bases=len(scan.kbs), documents=started)


# D16 batch 3: reconciling one runtime is a Helm apply plus a gRPC handshake
# against a pod that may be pulling an image on a cold node. A minute is roomy
# for the steady-state case (one dial) and still short enough that a wedged
# apply is retried rather than holding the tick.
_RUNTIME_RECONCILE_TIMEOUT = timedelta(seconds=60)
# Two attempts, not three: the sweep runs every health interval, so a runtime
# that fails both attempts is retried in under a minute anyway by the next tick.
# Burning more attempts here only lengthens the tick that is already failing.
_RUNTIME_RECONCILE_RETRY = RetryPolicy(maximum_attempts=2)
#: Concurrent reconciles per tick. Each is one Helm apply and one dial, so the
#: ceiling is about being polite to the API server rather than about this
#: worker's CPU.
_RUNTIME_FAN_OUT = 8

#: D16 batch 6 Pipeline B. A build is a package install and a few layers pushed
#: to a registry — minutes, not seconds, and nothing like the reconcile above.
_APP_BUILD_TIMEOUT = timedelta(minutes=15)
#: One attempt. A build that failed left a reason on the version row, and the
#: publisher is the one who has to act on it; retrying it here would spend
#: fifteen more minutes reproducing a message they can already read. A version
#: whose *worker* died is picked up again by the next scan, which is a different
#: case and the one retries would have been for.
_APP_BUILD_RETRY = RetryPolicy(maximum_attempts=1)
#: Concurrent builds per tick. Bounded by what one BuildKit can usefully do at
#: once, not by this worker — the worker is waiting on a daemon, and letting
#: twenty builds queue inside it would only move the queue somewhere with less
#: visibility.
_APP_BUILD_FAN_OUT = 3


@workflow.defn
class WorkspaceRuntimeSweepWorkflow:
    """D16 batch 3 App Runtime reconciliation (tamtree-system): the actuator
    behind `workspace_runtimes`.

    Every tick asks which runtimes need attention — anything not `ready`, plus
    the `ready` ones whose health report has aged out — and reconciles each one:
    install or roll the workspace's chart, dial the pod, write back what it
    said about itself. Nothing else writes observed state, which is what lets
    every reader treat the row as fact rather than as an intention.

    **The health interval is a security parameter.** SEC-D3's isolation floor is
    checked at admission against the *stored* isolation report, so a runtime
    that stops meeting the floor keeps admitting work until this sweep notices.
    That is the trade the ledger makes deliberately (admission runs on the API
    process, which has no business dialing a tenant's pod), and this tick is the
    other half of it.

    **One failing runtime is not the fleet's problem.** Each workspace gets its
    own activity, its own retry budget and its own failure: a tenant whose
    cluster is having a bad minute does not delay anyone else's reconcile, and
    the tick reports how many failed rather than failing itself. A sweep that
    raised would be retried whole by the schedule, re-reconciling every healthy
    runtime to get back to the one that was broken.
    """

    @workflow.run
    async def run(self, inp: RuntimeSweepInput) -> RuntimeSweepResult:
        # The gateway first, and the order is the only ordering constraint in
        # this workflow. A runtime installed later in this tick may start making
        # requests the moment its pod is up, and a listener that is not there
        # yet is a tenant's first Code step failing to connect. The reverse — a
        # listener for a pod that does not exist yet — costs nothing.
        #
        # Not gathered with the fan-out, and not allowed to fail the tick: a
        # gateway that could not be applied leaves every tenant on the last
        # policy that rendered, which is a stale allowlist rather than an open
        # one, and no reason to stop reconciling the fleet's health.
        try:
            gateway: EgressGatewayResult = await workflow.execute_activity_method(
                WorkspaceRuntimeActivities.reconcile_egress_gateway,
                inp,
                start_to_close_timeout=_RUNTIME_RECONCILE_TIMEOUT,
                # Two attempts, like a per-workspace reconcile and for the same
                # reason with more force: this is one `helm upgrade` against the
                # whole fleet's policy, the next tick is a minute away, and
                # burning five attempts on a cluster that is refusing applies
                # only lengthens a tick that is already failing.
                retry_policy=_RUNTIME_RECONCILE_RETRY,
            )
        except ActivityError:
            gateway = EgressGatewayResult()
        scan: RuntimeSweepScan = await workflow.execute_activity_method(
            WorkspaceRuntimeActivities.scan_runtimes,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        semaphore = asyncio.Semaphore(_RUNTIME_FAN_OUT)

        async def _one(workspace_id: str) -> RuntimeReconcileResult | None:
            async with semaphore:
                try:
                    return await workflow.execute_activity_method(
                        WorkspaceRuntimeActivities.reconcile_runtime,
                        RuntimeReconcileInput(workspace_id=workspace_id),
                        start_to_close_timeout=_RUNTIME_RECONCILE_TIMEOUT,
                        retry_policy=_RUNTIME_RECONCILE_RETRY,
                    )
                except ActivityError:
                    # Counted, not raised, and deliberately not written to the
                    # row from here: a workflow that could not reach the
                    # reconciler cannot know whether the runtime is unhealthy or
                    # the *worker* is, and marking a healthy tenant's runtime
                    # unhealthy would take their `code_node` away for a fault
                    # that was ours.
                    return None

        outcomes = list(await asyncio.gather(*(_one(ws) for ws in scan.workspace_ids)))
        reconciled = [outcome for outcome in outcomes if outcome is not None]
        return RuntimeSweepResult(
            scanned=len(scan.workspace_ids),
            reconciled=len(reconciled),
            changed=sum(1 for outcome in reconciled if outcome.changed),
            failed=len(outcomes) - len(reconciled),
            gateway_workspaces=gateway.workspaces,
            gateway_applied=gateway.applied,
        )


@workflow.defn
class AppBuildSweepWorkflow:
    """D16 batch 6 Pipeline B (tamtree-system): published App versions become
    images.

    A publish inserts a version row as `pending` and returns — deliberately, so
    a developer's `tamtree publish` does not hold a connection open for the two
    minutes a cold build takes. This tick is what makes `pending` a promise:
    every version waiting for an image, claimed one at a time, built, scanned,
    and written back as `ready` or `failed` with a reason the publisher can read.

    **A failed build is not this workflow's failure.** An App whose packages
    will not install fails every time it is tried, and a tick that raised on it
    would be retried whole by the schedule, rebuilding everyone else's queue to
    get back to the one that cannot work. So each build is its own activity, its
    outcome is counted, and the version row carries the reason.

    **The queue is first-come.** The scan orders by publish time and the tick is
    capped, so a workspace that publishes twenty Apps in a minute waits behind
    the versions published before them rather than in front of them.
    """

    @workflow.run
    async def run(self, inp: AppBuildSweepInput) -> AppBuildSweepResult:
        scan: AppBuildScan = await workflow.execute_activity_method(
            AppBuildActivities.scan_app_builds,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        semaphore = asyncio.Semaphore(_APP_BUILD_FAN_OUT)

        async def _one(target: AppBuildTarget) -> AppBuildResult | None:
            async with semaphore:
                try:
                    return await workflow.execute_activity_method(
                        AppBuildActivities.build_app_version,
                        AppBuildInput(
                            workspace_id=target.workspace_id, version_id=target.version_id
                        ),
                        start_to_close_timeout=_APP_BUILD_TIMEOUT,
                        retry_policy=_APP_BUILD_RETRY,
                    )
                except ActivityError:
                    # Counted, not raised, and deliberately not written to the
                    # row from here: a workflow that could not reach the builder
                    # cannot tell a broken App from a broken worker, and marking
                    # a publisher's version `failed` for a fault that was ours
                    # would make them republish to find out.
                    return None

        outcomes = list(await asyncio.gather(*(_one(target) for target in scan.targets)))
        built = [outcome for outcome in outcomes if outcome is not None]
        # D-RT10 (a). Built is not runnable: a version needs a pod, and the pod
        # is what the workspace runtime forwards to. Reconciled here rather than
        # on a schedule of its own because it is the same promise on the same
        # cadence — a publish becomes callable — and because it converges, so it
        # is cheap to run on a tick that had nothing to build.
        try:
            deployments: AppDeploymentReconcileResult = await workflow.execute_activity_method(
                AppBuildActivities.reconcile_app_deployments,
                inp,
                start_to_close_timeout=_APP_BUILD_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError:
            # Counted as nothing moved, not raised. The builds above already
            # landed and their rows are written; failing the tick here would
            # retry the whole queue to reach a helm that is still unreachable.
            deployments = AppDeploymentReconcileResult()
        return AppBuildSweepResult(
            scanned=len(scan.targets),
            built=len(built),
            ready=sum(1 for outcome in built if outcome.status == "ready"),
            failed=len(outcomes) - len(built) + sum(1 for o in built if o.status == "failed"),
            deployed=deployments.installed,
            retired=deployments.removed,
        )


@workflow.defn
class AppImageGcWorkflow:
    """D16 batch 6 App-image GC (tamtree-system, REM-7): the hourly sweep that
    deletes App images nothing can run any more.

    Separate from the build sweep, which runs every thirty seconds: this one
    lists a whole registry catalog, and a superseded image lingering another
    hour costs storage rather than correctness. Fail-soft and idempotent for the
    reason `BinaryGcWorkflow` is — what survives is recomputed from the database
    each time, so a skipped or retried tick converges rather than compounding.

    **What it must never collect is what a flow still pins**, and that rule
    lives behind the seam with the database that can answer it. The workflow's
    only contribution is the cadence.
    """

    @workflow.run
    async def run(self, inp: AppImageGcInput) -> AppImageGcResult:
        return await workflow.execute_activity_method(
            AppBuildActivities.collect_app_images,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class ComposerWorkflow:
    """§20.3 one workflow-composer turn (tamtree-system namespace).

    A single activity, wrapped so that *every* failure path still terminates
    the panel's SSE stream. The runner reports its own failures on the stream
    (`composer_done(status="failed")` + `run_failed`) and only raises for the
    crashes it cannot narrate — a missing input document, an unresolvable model
    profile, a worker lost mid-turn. `fail_composer_turn` is the backstop for
    exactly those: without it the panel would tail an open connection forever.

    Single attempt: a composer turn has no checkpoint, so a retry re-spends
    tokens redoing edits the user has already watched stream in. Fail loud.

    Composing shares no run row with the run engine — it is an editing session,
    not a run (D-CO5), so there is no status to transition and nothing to
    finalize beyond the stream itself."""

    @workflow.run
    async def run(self, inp: ComposerTurnInput) -> ComposerTurnResult:
        try:
            result: ComposerTurnResult = await workflow.execute_activity_method(
                ComposerActivities.run_composer_turn,
                inp,
                start_to_close_timeout=_COMPOSER_TIMEOUT,
                heartbeat_timeout=_COMPOSER_HEARTBEAT,
                retry_policy=_COMPOSER_RETRY,
            )
        except ActivityError as error:
            await workflow.execute_activity_method(
                ComposerActivities.fail_composer_turn,
                ComposerTurnFail(
                    turn_id=inp.turn_id,
                    workspace_id=inp.workspace_id,
                    # Sanitized: the raw cause can carry a provider error body,
                    # and this string is rendered in the panel.
                    message="The composer could not finish this turn.",
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            workflow.logger.warning("composer turn failed: %s", _error_message(error))
            raise
        return result


#: Step Workbench 1.6: a Test step is answered in a request, so it is bounded
#: like one — longer than a model call, far shorter than a run's step.
_STEP_TEST_TIMEOUT = timedelta(minutes=5)


@workflow.defn
class StepTestWorkflow:
    """Step Workbench 1.6 (D11): one ephemeral Test step, on the worker that
    runs the flow's steps, through the same step machinery a run uses — so a
    Test step and a run of the same step cannot behave differently, and tenant
    code never executes in the API process.

    Not a run: no run row, no step record, no event. The unknown upstream
    steps run first, in order, then the tested step; it stops at the first
    step that does not succeed. One attempt each: a retry would repeat a live
    send the author confirmed once."""

    @workflow.run
    async def run(self, inp: StepTestRun) -> StepTestOutcome:
        outcome = StepTestOutcome()
        variables = dict(inp.variables)
        for index, node_id in enumerate(inp.steps):
            last = index == len(inp.steps) - 1
            result = await workflow.execute_activity_method(
                PipelineActivities.test_step,
                StepTestInput(
                    run=inp.run,
                    node_id=node_id,
                    inputs_ref=inp.inputs_ref if last else None,
                    item_index=inp.item_index if last else None,
                    variables=variables,
                ),
                start_to_close_timeout=_STEP_TEST_TIMEOUT,
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
            outcome.results.append(result)
            if result.status != "succeeded":
                break
            if result.variables_after is not None:
                variables = dict(result.variables_after)
        return outcome


@workflow.defn
class PrivacyEraseWorkflow:
    """P6.8 GDPR erase (tamtree-system): the worker-only slice of a subject
    erase — deletes the LangGraph thread store for the subject's conversations.
    Run history, memories, KB docs, and the end_user rows are purged
    synchronously by `POST /api/privacy/erase`; only the `threads` schema is
    unreachable from the API role (§10.3), so it is erased here."""

    @workflow.run
    async def run(self, inp: PrivacyEraseInput) -> None:
        if not inp.conversation_ids:
            return
        await workflow.execute_activity_method(
            CrewActivities.erase_threads,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class BinaryGcWorkflow:
    """P14 T9.2 orphan-scratch GC (tamtree-system): one scheduled sweep that
    reclaims run-orphan `ws/{ws}/binary/{id}` objects older than the TTL. Runs
    on a fixed system Schedule (overlap SKIP, so a slow sweep is never doubled);
    fail-soft — a raising sweep is retried by `_HOUSEKEEPING_RETRY` and the next
    tick catches up (the TTL cutoff makes it idempotent)."""

    @workflow.run
    async def run(self, inp: BinaryGcInput) -> BinaryGcResult:
        return await workflow.execute_activity_method(
            PipelineActivities.sweep_orphan_binaries,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class AssetTrashPurgeWorkflow:
    """AD3.4 + AD4.2 (tamtree-system): the daily asset trash sweep — retention
    moves stale run outputs to the trash where a workspace has it on, then
    assets trashed past the window are deleted with their bytes. Fail-soft and
    idempotent like `BinaryGcWorkflow`: every cutoff is absolute."""

    @workflow.run
    async def run(self, inp: AssetTrashPurgeInput) -> AssetTrashPurgeResult:
        return await workflow.execute_activity_method(
            PipelineActivities.purge_asset_trash,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class AssetExpiryWorkflow:
    """H1 (tamtree-system): the hourly asset expiry sweep — live assets past
    their `expires_at` (knowledge uploads, 24 hours) move to the trash. Hourly,
    apart from the daily trash sweep, so a 24-hour clock means 24 hours rather
    than up to 48. Idempotent: the cutoff is absolute."""

    @workflow.run
    async def run(self, inp: AssetExpiryInput) -> AssetExpiryResult:
        return await workflow.execute_activity_method(
            PipelineActivities.sweep_expired_assets,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class TraceRetentionWorkflow:
    """OB-T1 persisted-trace retention (tamtree-system): the daily sweep that
    drops `run_events` past each workspace's `trace_retention_days` window,
    plus the captured LLM payloads those rows referenced (OB-T2).

    Fail-soft and idempotent for the same reasons as `BinaryGcWorkflow`: the
    cutoff is absolute, so a retried or skipped tick converges — the next one
    simply deletes a slightly larger set."""

    @workflow.run
    async def run(self, inp: TraceRetentionInput) -> TraceRetentionResult:
        return await workflow.execute_activity_method(
            PipelineActivities.purge_expired_traces,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class ResumeTokenSweepWorkflow:
    """cloud-functions F2 (tamtree-system): the hourly `resume_tokens` sweep —
    the §5.2 backstop that revokes tokens whose activity died before returning,
    and the §5.4 retention prune. Hourly, because the backstop's cutoff is an
    hour and a revoked-late token is a live URL for that long.

    Fail-soft and idempotent like `TraceRetentionWorkflow`: both cutoffs are
    absolute, so a retried or skipped tick converges."""

    @workflow.run
    async def run(self, inp: ResumeTokenSweepInput) -> ResumeTokenSweepResult:
        return await workflow.execute_activity_method(
            PipelineActivities.sweep_resume_tokens,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class DigestSweepWorkflow:
    """Digest D6 (tamtree-system): the hourly sweep. Re-signals every key
    whose oldest waiting item is older than its `max_wait` plus a grace — its
    signal was lost between the row insert and `signal_with_start` — and
    deletes released rows past retention.

    Fail-soft and idempotent like `ResumeTokenSweepWorkflow`: a re-signal of a
    live key is a no-op signal, and the retention cutoff is absolute."""

    @workflow.run
    async def run(self, inp: DigestSweepInput) -> DigestSweepResult:
        return await workflow.execute_activity_method(
            DigestActivities.sweep_digests,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class GuardrailDriftWorkflow:
    """OB2-T9 guardrail drift (tamtree-system): the daily tick that asks, per
    (workspace, detector, flow, flow_version), whether a check's firing rate
    per run has moved against the window before it.

    Per-workspace fan-out with per-workspace fail isolation, the same shape
    P7.6's `OnlineEvalWorkflow` uses: a tenant whose pass raises is skipped for
    this tick and picked up by the next one, because the comparison is over a
    trailing window and nothing about it is cumulative. Observability, never
    enforcement — a drift alert tells someone; it stops nothing."""

    @workflow.run
    async def run(self, inp: GuardrailDriftInput) -> GuardrailDriftTickResult:
        targets = await workflow.execute_activity_method(
            GuardrailActivities.list_drift_targets,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        result = GuardrailDriftTickResult(workspaces=len(targets.targets))
        for target in targets.targets:
            try:
                pass_result = await workflow.execute_activity_method(
                    GuardrailActivities.detect_guardrail_drift,
                    target,
                    start_to_close_timeout=_GC_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
            except ActivityError:
                workflow.logger.warning(
                    "guardrail drift pass failed; skipping workspace this tick", exc_info=True
                )
                continue
            result.alerts += len(pass_result.alerts)
        return result


@workflow.defn
class PartitionMaintenanceWorkflow:
    """OB2-T6 §10.4 partition maintenance (tamtree-system): the daily tick that
    keeps the month-partitioned tables' partitions ahead of the clock — the
    owner five migrations deferred to and none of them created.

    Idempotent for a stronger reason than the other housekeeping sweeps: the
    unit of work is "this month exists", so a retried or doubled tick finds
    nothing to do. Unlike them it is not really fail-*soft* — a month that
    never gets created rejects every insert into that table — which is why the
    cadence is daily against a two-month lookahead rather than a single
    monthly attempt."""

    @workflow.run
    async def run(self, inp: PartitionMaintenanceInput) -> PartitionMaintenanceResult:
        return await workflow.execute_activity_method(
            PipelineActivities.ensure_partitions,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class SearchReconcileWorkflow:
    """search-box S1 (tamtree-system): the nightly repair of the global
    search index. Triggers keep `search_documents` current in each write's own
    transaction; this tick inserts what they missed and deletes orphans.

    Idempotent and fail-soft: the unit of work is "this row exists, that one
    does not", so a retried or skipped tick converges on the next one."""

    @workflow.run
    async def run(self, inp: SearchReconcileInput) -> SearchReconcileResult:
        return await workflow.execute_activity_method(
            PipelineActivities.reconcile_search_index,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


# P7.4: per-case activity envelope — the child run itself is bounded by the
# activity's internal CASE_RUN_TIMEOUT_S; the start-to-close covers it plus
# the assertion pass (judge calls). One retry: run creation is idempotent per
# (eval_run_id, case_id) and the child workflow id is deterministic.
_EVAL_CASE_TIMEOUT = timedelta(minutes=10)
_EVAL_CASE_RETRY = RetryPolicy(maximum_attempts=2)
_EVAL_FAN_OUT = 4  # concurrent case runs per eval run


@workflow.defn
class EvalRunWorkflow:
    """P7.4 WS4 offline evals (tamtree-system): fan the suite's cases out as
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
                    # Fail-closed (WS4): an uncheckable case fails with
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


# P7.5 promotion gate: activation is a quick DB write plus (for an active flow)
# Temporal-Schedule re-registration; idempotent, so retries are safe.
_PROMOTION_FINALIZE_TIMEOUT = timedelta(seconds=60)


@workflow.defn
class PromotionWorkflow:
    """P7.5 WS4 promotion gate (tamtree-system): run one `EvalRunWorkflow` per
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


# P7.6 online quality: one judge model call per sample; the rollup is a pair
# of aggregate statements. Judge failures are recorded gateway-side (fail-soft
# error rows), so a raised judge activity means infrastructure trouble — retry
# once, then drop the sample (the anti-join re-offers the run next tick).
_ONLINE_JUDGE_TIMEOUT = timedelta(seconds=120)
_ONLINE_JUDGE_RETRY = RetryPolicy(maximum_attempts=2)
_ONLINE_FAN_OUT = 4  # concurrent judge calls per workspace


@workflow.defn
class OnlineEvalWorkflow:
    """P7.6 WS4 online quality (tamtree-system): the hourly Temporal-Schedule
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


@workflow.defn
class SkillScanWorkflow:
    """P7.8 async skill scan (tamtree-system, WS3/D6). Upgrades the P4.8 interim
    synchronous scan: load the SKILL.md version, run the secret/entropy +
    injection heuristics + size scan behind the `SkillScanGateway` seam, persist
    the verdict, and — on a clean/pending → quarantined flip — detach the version
    from every agent and write an audit row. Dispatched best-effort on skill
    create/edit and on a workspace policy change; it shares no run row with the
    run engine (system housekeeping, not a user run).

    One bounded activity does the work (scanning markdown is fast). Fail-closed
    (D6): if the scan cannot complete after retries, the version is left
    `pending` — still non-attachable per the attach checks — never `clean`."""

    @workflow.run
    async def run(self, inp: SkillScanInput) -> SkillScanResult:
        try:
            return await workflow.execute_activity_method(
                SkillScanActivities.run_skill_scan,
                inp,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError as error:
            await workflow.execute_activity_method(
                SkillScanActivities.mark_scan_failed,
                SkillScanFail(
                    workspace_id=inp.workspace_id,
                    skill_version_id=inp.skill_version_id,
                    error=_error_message(error),
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            raise


@workflow.defn
class CodePackageResolveWorkflow:
    """CN6 async package resolution (tamtree-system, T3.1). Query the public
    registry for each declared package, fill a blank version with the newest
    available **once**, and record exact versions plus registry hashes as a
    lockfile on the `code_package_sets` row. Dispatched best-effort on flow save;
    it shares no run row with the run engine (system housekeeping).

    One bounded activity does the work (a handful of registry metadata calls).
    Fail-closed (D-CN3): if resolution cannot complete after retries the set is
    marked `failed`, never `ready` — and execution against a non-ready set is a
    plain node error, so an unresolvable package can never become an implicit
    registry fetch inside a run."""

    @workflow.run
    async def run(self, inp: CodePackageResolveInput) -> CodePackageResolveResult:
        try:
            return await workflow.execute_activity_method(
                CodePackageActivities.resolve_code_packages,
                inp,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError as error:
            await workflow.execute_activity_method(
                CodePackageActivities.mark_resolve_failed,
                CodePackageResolveFail(
                    workspace_id=inp.workspace_id,
                    package_set_id=inp.package_set_id,
                    error=_error_message(error),
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            raise

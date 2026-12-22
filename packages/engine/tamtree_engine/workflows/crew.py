"""`CrewWorkflow` and `CrewMemberWorkflow`: a crew run and its members' turns."""

import asyncio
import contextlib
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import Priority, RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    ChildWorkflowError,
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

    from tamtree_engine.activities.crew import CrewActivities
    from tamtree_engine.activities.pipeline import PipelineActivities
    from tamtree_engine.crew_members import member_run, member_task_gate, member_thread_id
    from tamtree_engine.models import (
        CONVERSATION_BUSY,
        MAX_NESTING_DEPTH,
        SEND_HUMAN_INPUT_UPDATE,
        AsyncGuardrailInput,
        CollectPipelineCallInput,
        CrewMemberInput,
        CrewRunInput,
        CrewSegmentInput,
        CrewSpec,
        ExtractUserMemoryInput,
        FinalizeConversationInput,
        FinalizeRunInput,
        HumanKind,
        HumanMessage,
        MemberStep,
        ParkCrewForHumanInput,
        PipelineCallPlan,
        PipelineCallResult,
        PreparePipelineCallInput,
        RecordSegmentUsageInput,
        ResumeCrewFromHumanInput,
        ResumeValue,
        RunCodeToolInput,
        RunInput,
        RunOutput,
        RunStatus,
        RunToolInput,
        SegmentResult,
        TakeTurnInputInput,
    )

    # The sweep names the ingest queue directly. Every other child start
    # here is a *run*, whose queue is chosen per flow by an activity;
    # an ingest has no flow and has always been TQ_HEAVY, so there is nothing
    # to decide and nothing to carry through history. The `code_run`
    # activity names TQ_DEFAULT the same way: where Code steps run.
    from tamtree_engine.runtime import TQ_DEFAULT, TQ_TOOL

from tamtree_engine.workflows._shared import (
    _HOUSEKEEPING_RETRY,
    _HOUSEKEEPING_TIMEOUT,
    _RETRY_CEILING,
    _TRANSIENT_RETRY,
    _budget_cancelled,
    _error_message,
    _failed_unless_cancelled,
    _is_tenant_fault,
    _run_async_guardrails,
    _run_error,
)
from tamtree_engine.workflows.pipeline import (
    PipelineWorkflow,
    _start_error_flow,
)

_CONTINUE_AS_NEW_TURNS = 40  # Continue-As-New threshold (fixed)

#: One crew segment. Safe to retry because the harness resumes from its last
#: `TenantCheckpointer` checkpoint rather than replaying the turn —
#: and after only a `transient.*` gets here at all, which is what makes
#: three attempts a reasonable budget instead of three identical failures.
_SEGMENT_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=_RETRY_CEILING,
    maximum_attempts=3,
)

#: Crew step mode S3: a `side_effect` tool gets one attempt, because
#: running it again could act twice. An `idempotent` one retries like any
#: other network work (`_TRANSIENT_RETRY`).
_TOOL_ONCE = RetryPolicy(maximum_attempts=1)
#: `run_tool` beats every 10 s while its tool runs (a background task).
_TOOL_HEARTBEAT = timedelta(seconds=30)
#: Over the tool's own `ToolLimits.timeout_s`: staging, and the result write.
_TOOL_GRACE = timedelta(seconds=30)
#: The rule for a failure that is a result rather than the turn's end.
_TOOL_FAILURE_IS_A_RESULT = frozenset({ErrorCategory.TRANSIENT, ErrorCategory.PLATFORM})

#: `code_run` calls one agent may make between human replies.
CODE_RUN_MAX_CALLS = 20
# Memory extraction makes an LLM + embedding call, so it needs a longer
# window than the other housekeeping activities; retries are bounded (the write
# is idempotent on a deterministic memory id) and any final failure is swallowed
# so a best-effort step can never fail an already-succeeded run.
_MEMORY_TIMEOUT = timedelta(seconds=120)
_MEMORY_RETRY = RetryPolicy(maximum_attempts=2)
# Crew lead panel: a crew that runs out of turns follows `on_max_iterations`
# (fail by default) instead of finishing "succeeded" with no answer, and never
# rolls over into a run with no turns left. Runs already in flight replay the
# old way.
_CREW_TURN_LIMIT_PATCH = "crew-turn-limit"
# Crew step mode (Phase H): a segment is one model call, with its own
# timeouts, and the run may roll over when Temporal suggests it. Deprecated
# 2026-11-09: step mode is the only path and no run that began in
# process is still open, so every history either carries the marker or
# starts without it on the step path.
_CREW_STEP_MODE_PATCH = "crew-step-mode"
#: A step is one model call: the 600 s call deadline (`CREW_CALL_DEADLINE_S`
#: in `tamtree_ai.providers.chat_model`, restated, as the engine does not import it) plus
#: 60 s for the step's load, save and in-process tools.
_STEP_TIMEOUT = timedelta(seconds=600 + 60)
#: The per-chunk progress beats while the call streams.
_STEP_HEARTBEAT = timedelta(seconds=60)
# Chat midturn message: a chat turn's ending starts the conversation's next
# queued turn (`advance_conversation`) instead of only clearing the pointer
# (`finalize_conversation`). Runs already in flight replay the old activity.
_CREW_ADVANCE_PATCH = "crew-advance-conversation"
# (design): how long a turn started by Update-with-Start waits for the
# Update carrying its message before reading it from Postgres instead.
_FIRST_INPUT_WAIT = timedelta(seconds=30)


async def _run_parked_tool(inp: CrewRunInput, tool: dict[str, Any]) -> dict[str, Any]:
    """Crew step mode S3: run one parked tool call on `tq-tool` and return
    what the call resumes with. Its retry class picks the policy,
    its own timeout bounds the attempt, and `fairness_key` keeps one busy
    workspace from starving the others on the shared queue.

    A failure that is still a failure after its retries is the lead's to
    handle, as on the in-process path: an outage, a timeout or our own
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
        # (`tamtree_ai.tools.failures`), not an ordinary `ok: false` answer.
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
    """One `code_run` call on engine-workers (`tq-default`), never in
    the ai-worker that ran the step. The caller keeps the per-turn cap.
    `member` (crew economy): a member's call uses its own scratch doc. An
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


@workflow.defn
class CrewMemberWorkflow:
    """Crew step mode: one delegation. The lead's `task` call parked as a
    `delegate` request, and this child runs that member's step loop on its own
    thread: one model call per step through `run_crew_segment`, its parked
    tools as `run_tool` activities, until it answers.

    It returns what the lead's `task` resumes with (`tamtree_ai.crew.delegate`):
    `{"ok": true, "reply" | "reply_ref", "read_untrusted", "binary"}`, or
    `{"ok": false, "error"}` for a member that ran out of turns. A step that
    failed for good fails the child; the parent decides whether that is a
    result for the lead or the end of the turn. `"stop"` marks a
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
                    # An argument only, so replay does not compare it.
                    member=member.model_copy(update={"last_step": turns + 1 >= inp.max_turns}),
                ),
                start_to_close_timeout=_STEP_TIMEOUT,
                heartbeat_timeout=_STEP_HEARTBEAT,
                retry_policy=_SEGMENT_RETRY,
                # Steps are spread across workspaces by the queue's
                # fairness, not held to a per-worker cap (as `run_tool`).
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
        `{interrupt id: result}` for the one resume. A member has no
        `task` or `run_pipeline` (depth 1), so only tools and code."""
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
        """For a member: its own cap, and an ordinal under its delegation."""
        self._code_runs += 1
        if self._code_runs > CODE_RUN_MAX_CALLS:
            return {
                "ok": False,
                "error": f"code_run is limited to {CODE_RUN_MAX_CALLS} calls per turn.",
            }
        member = inp.member
        ordinal = f"m{member.lead_turn}.{member.call_id}.{turns}.{self._code_runs}"
        return await _run_code_call(inp.run, call, ordinal, member)


def _may_roll_over(turns: int, crew: CrewSpec) -> bool:
    """Continue-As-New, but only while turns remain: a run rolled over
    with its turns spent would leave the loop at once, without what this one
    knew (`last_said`). Asked of the patch only where the answer differs.

    Step mode also rolls over when Temporal suggests it: a run makes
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


def _turn_limit_answer(crew: CrewSpec, last_said: str | None) -> str | None:
    """Every turn used, no answer. Failing is the default: finishing
    "succeeded" with nothing to show is how a looping crew used to
    pass for a working one. `return_last` answers with what the lead last said."""
    if crew.on_max_iterations == "fail":
        message = (
            f"Stopped at the {crew.max_iterations}-turn limit for one run before the crew answered."
        )
        raise ApplicationError(
            message, RunError.of("workflow.turn_limit", message), non_retryable=True
        )
    return last_said or None


@workflow.defn
class CrewWorkflow:
    """The normative pseudocode, implemented exactly.

    The workflow only meters segments and parks on human input; every turn
    of the Think→Act→Observe loop runs inside `run_crew_segment` on the
    deepagents harness (checkpoint-resume makes the 3x retry safe).
    Continue-As-New at 40 turns keeps history bounded regardless of
    `max_iterations`.
    """

    @workflow.init
    def __init__(self, inp: CrewRunInput) -> None:
        self._inbox: list[HumanMessage] = []
        # Chat midturn message: each inbox entry's `conversation_messages`
        # id — the update id for `send_human_input`, None for a signal.
        self._inbox_ids: list[str | None] = []
        # True only while the crew is parked waiting on a person: one of the
        # two states in which `send_human_input` takes a message.
        self._parked = False
        # (design): the other — a turn started by Update-with-Start,
        # before it has its first message. Read from the input here, because
        # that Update is applied before `run` executes a line. A turn started
        # the old way (`resume_value`, or a Continue-As-New) has its input.
        self._first_input_open = (
            inp.input_message_id is not None
            and inp.resume_value is None
            and inp.start_turns == 0
            and not inp.nested
        )
        # See `PipelineWorkflow._finalized`.
        self._finalized = False
        # `code_run` calls since the last human reply (capped), and in
        # this execution (keys each call's step row).
        self._code_runs = 0
        self._code_run_seq = 0
        # Binary refs a member's tools wrote in its child, for the run's
        # output item. Taken by the step loop after each `tool_calls` step.
        self._member_binary: dict[str, BinaryRef] = {}
        # S4b-3: members ask a person one at a time (one inbox).
        self._human_gate = asyncio.Lock()
        self._member_locks: dict[str, asyncio.Lock] = {}  # `member_task_gate`

    @workflow.signal
    def human_input(self, msg: HumanMessage) -> None:
        self._inbox.append(msg)
        self._inbox_ids.append(None)

    @workflow.update(name=SEND_HUMAN_INPUT_UPDATE)
    def send_human_input(self, msg: HumanMessage) -> None:
        """Chat midturn message (design): a message routing offers this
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
            # Chat midturn message: start the next queued turn, or clear
            # the pointer when nothing waits. Every ending comes through here
            # — a failed or stopped turn doesn't take the next one with it.
            await workflow.execute_activity_method(
                CrewActivities.advance_conversation,
                pointer,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            return output
        # Finalize_conversation: clear the routing pointer so the next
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
    ) -> RunOutput:
        """Terminal path. A nested crew-as-node shares the
        parent run row and has a synthetic thread, so it records no terminal
        status or conversation pointer — it returns the outcome (with the
        final answer and any binary refs) for the parent pipeline to
        persist as the node output.

        Only the success and cancel endings come through here; a failure goes
        through `_fail_terminally`, which has a classified `RunError` to carry.
        `cancel_reason` is prose because a cancel is not a fault."""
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
            # The answer rides into finalize so it is kept as the run's
            # output. Activity input only — the command sequence is unchanged,
            # so a history recorded before this replays as it was.
            FinalizeRunInput(
                run=run,
                status=status,
                cancel_reason=cancel_reason,
                answer=answer,
                structured=structured,
            ),
            inp.conversation_id,
        )
        # Per-end-user memory: on a successful chat run with a resolved
        # end user, extract durable facts into scope=user memory. This check
        # is a cheap deterministic pre-filter on payload fields; the
        # authoritative memory_mode gate lives in the runner, which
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
        """Pipeline-as-tool: run the referenced pipeline as a child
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
                    simulate=inp.simulate,  # The whole run tree simulates
                ),
                id=f"run-{inp.run_id}-{plan.step_prefix}",
                task_queue=plan.task_queue,
            )
        except ChildWorkflowError as error:
            return _failed_unless_cancelled(inp.run_id, error, str(error.cause or error))

    @workflow.run
    async def run(self, inp: CrewRunInput) -> RunOutput:
        """Outer catch-all — the `load_crew` gap, closed.

        The inner per-segment handler finalizes what it sees (and fires the
         error flow with node context). It never saw `load_crew`, the
        park/resume activities, or `_finish` itself: a failure there left the
        run row non-terminal forever, with nothing in the workspace at all.
        """
        try:
            return await self._execute(inp)
        except Exception as error:
            # A Stop that lands while an activity is in flight reaches here as
            # that activity's `ActivityError(cause=CancelledError)`, not as a
            # bare cancel — and was finalized `failed` as an internal error.
            # A chat crew's park is a DB call now, so a Stop now often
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
        """Terminalize, then decide whether the workflow itself failed.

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
        # finalize_run takes the plain run coordinates.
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
        turns = inp.start_turns  # set on Continue-As-New
        resume = await self._first_turn_input(inp, run)
        if isinstance(resume, RunOutput):
            return resume
        answer: str | None = None
        citations: list[dict[str, Any]] = []
        structured: dict[str, Any] | None = None
        answered = False
        # What the lead last said in a segment that ran out of turns — the
        # answer when `on_max_iterations` is "return_last".
        last_said: str | None = None
        # Refs accumulate across every segment (a tool may emit
        # binary in a segment that then parks or rolls the turn budget) and
        # across Continue-As-New (via `carried_binary`), so the crew node's
        # output item carries the full set — not just the last generation's.
        binary: dict[str, BinaryRef] = dict(inp.carried_binary)
        workflow.deprecate_patch(_CREW_STEP_MODE_PATCH)
        while turns < crew.max_iterations:
            seg = await self._run_segment(inp, run, crew, turns, resume)
            if inp.input_message_id is not None:
                # The first segment claimed the message; later segments
                # and a Continue-As-New have nothing left to claim.
                inp = inp.model_copy(update={"input_message_id": None})
            stop = await self._segment_stop(inp, run, crew, seg)
            if stop is not None:
                return stop
            turns += seg.turns_used
            binary.update(seg.binary)  # Keep refs from non-final segments too
            if seg.kind == "turn_budget" and seg.answer:
                last_said = seg.answer
            if seg.kind == "final_answer":
                answer = seg.answer
                citations = seg.citations
                structured = seg.structured
                answered = True
                break
            resumed = await self._resume_segment(inp, run, crew, seg, turns, binary)
            if isinstance(resumed, RunOutput):  # nested budget cancel propagated up
                return resumed
            resume = resumed
            if _may_roll_over(turns, crew):
                workflow.continue_as_new(inp.next_segment(turns, resume, binary))
        if not answered and workflow.patched(_CREW_TURN_LIMIT_PATCH):
            answer = _turn_limit_answer(crew, last_said)
        if answer:
            # Async guardrail tier: judge the final answer off the
            # hot path — it already streamed to the user during the segment.
            # Best-effort; a no-op unless a gateway and async detectors are
            # wired. Inline-tier checks ran per model call in the harness
            # middleware.
            await _run_async_guardrails(
                AsyncGuardrailInput(run=run, text=answer, citations=citations)
            )
        return await self._finish(
            inp, run, "succeeded", answer=answer, binary=binary, structured=structured
        )

    async def _first_turn_input(self, inp: CrewRunInput, run: RunInput) -> ResumeValue | RunOutput:
        """What the first segment resumes with: the carried value, or, on
        the generation an Update-with-Start opened, that turn's message. A
        `RunOutput` means the message was superseded and the run finished."""
        if not self._first_input_open:
            return inp.resume_value
        # The Update-with-Start that opened this turn carries its
        # message. Postgres always has it too, so a lost Update costs
        # `_FIRST_INPUT_WAIT`, never the turn.
        with contextlib.suppress(TimeoutError):  # the builtin, as below
            await workflow.wait_condition(lambda: bool(self._inbox), timeout=_FIRST_INPUT_WAIT)
        self._first_input_open = False
        if self._inbox:
            self._inbox_ids.pop(0)
            return self._inbox.pop(0).resume_payload()
        taken = await workflow.execute_activity_method(
            CrewActivities.take_turn_input,
            TakeTurnInputInput(run=inp),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        if taken is None:
            return await self._finish(inp, run, "cancelled", cancel_reason="superseded")
        return taken.resume_payload()

    async def _run_segment(
        self, inp: CrewRunInput, run: RunInput, crew: CrewSpec, turns: int, resume: ResumeValue
    ) -> SegmentResult:
        """One segment of the lead's thread. A failed segment fails the run
        (a nested crew leaves that to its parent); a Stop propagates to `run`."""
        segment_input = CrewSegmentInput(
            run=inp,
            thread_id=inp.conversation_id,
            resume_value=resume,
            turn_budget=min(
                crew.segment_max_turns,  # default 10
                crew.max_iterations - turns,
            ),
            segment_seq=turns,  # deterministic usage-step key
            max_cost_usd=crew.max_cost_usd,
        )
        try:
            return await workflow.execute_activity_method(
                CrewActivities.run_crew_segment,
                segment_input,
                start_to_close_timeout=_STEP_TIMEOUT,
                heartbeat_timeout=_STEP_HEARTBEAT,
                retry_policy=_SEGMENT_RETRY,
                # A step's workspace fairness.
                priority=Priority(fairness_key=inp.workspace_id),
            )
        except ActivityError as error:
            if is_cancelled_exception(error):
                raise  # a Stop, not a failed segment: `run` finalizes it
            cause = error.cause
            if isinstance(cause, ActivityTimeoutError) and cause.last_heartbeat_details:
                # Crew segment resilience: the final attempt died with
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

    async def _segment_stop(
        self, inp: CrewRunInput, run: RunInput, crew: CrewSpec, seg: SegmentResult
    ) -> RunOutput | None:
        """Whether this segment ends the run before its kind is acted on:
        superseded, over the workspace budget, or over the run's cost cap."""
        if seg.superseded:
            return await self._finish(inp, run, "cancelled", cancel_reason="superseded")
        if seg.budget_exceeded:
            # Kill-switch: cancel at the segment boundary — never
            # start another segment once the workspace budget is spent.
            return await self._finish(inp, run, "cancelled", cancel_reason="budget_exceeded")
        if seg.cost_capped:
            # The author's own limit for one run, so a classified
            # tenant error rather than a cancel — and never retried. The
            # trace and usage rows the run wrote stay; a nested crew
            # reports it upward as a failed step (`_fail_terminally`).
            message = f"Stopped at the ${crew.max_cost_usd or 0:,.2f} cost limit for one run."
            raise ApplicationError(
                message, RunError.of("workflow.cost_limit", message), non_retryable=True
            )
        return None

    async def _resume_segment(
        self,
        inp: CrewRunInput,
        run: RunInput,
        crew: CrewSpec,
        seg: SegmentResult,
        turns: int,
        binary: dict[str, BinaryRef],
    ) -> ResumeValue | RunOutput:
        """What the next segment resumes with, after acting on why this one
        paused. A `RunOutput` is a nested budget cancel to propagate up."""
        if seg.kind == "pipeline_call":
            # The lead agent called `run_pipeline`. Run the child
            # pipeline (shared run, prefixed steps) and resume the parked
            # segment with its result — or an error for the agent to react.
            return await self._pipeline_call_resume(inp, run, seg.pipeline_call or {}, turns)
        if seg.kind == "tool_calls":
            # Phase H: the lead paused on several calls in one turn.
            # Run each, then resume the thread once with all the results.
            outcome = await self._tool_calls_resume(inp, run, seg, turns, crew)
            if not isinstance(outcome, RunOutput):
                binary.update(self._member_binary)  # Refs a member's tools wrote
                self._member_binary = {}
            return outcome
        if seg.kind == "code_run":
            # The agent called `code_run`. It runs on engine-workers
            # (`tq-default`), never in the ai-worker that ran the segment.
            return await self._code_run_resume(inp, seg.code_run or {}, turns)
        if seg.kind == "awaiting_human":
            reply: ResumeValue = await self._wait_for_human(
                inp, crew, seg.human_kind or "input", seg.prompt or "", seg.pending_tool
            )
            return reply
        # seg.kind == "turn_budget": the loop goes on with a fresh segment
        return None

    async def _wait_for_human(
        self,
        inp: CrewRunInput,
        crew: CrewSpec,
        kind: HumanKind,
        prompt: str,
        pending_tool: dict[str, Any] | None,
    ) -> Any:
        """Park the run on a question or an approval, the lead's or
        a member's, and return what the waiting agent resumes with: the
        person's reply, or the timeout's answer (an approval is rejected,
        never approved). The conversation has one inbox, so the caller asks
        one question at a time."""
        # A crew running as a pipeline node has no conversation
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
            # The person already answered — the message waiting in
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
            # Human_input_timeout policy: an approval gate is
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
        """Phase H: run every call a `tool_calls` segment parked on, in
        order, and return `{interrupt id: result}` for the one resume. The
        calls share a turn count, so each pipeline call takes the ordinal
        `<turns>-<n>` to keep its child's step prefix and workflow id unique.
        A nested budget cancel returns a `RunOutput` for the caller."""
        answers: dict[str, Any] = {}
        # S3: the step's parked tools run at once, each its own activity.
        # So do its delegations, each its own child, at most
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
        """Crew step mode: one delegation as a `CrewMemberWorkflow` child,
        once `gate` lets it start, and what the lead's `task` resumes with.

        The id is the run's workflow id plus the delegation (the lead's turn
        and call id), so a replay starts no second child. The member's thread
        sits under the conversation's, where a privacy erase finds it. A Stop
        cancels the run, and with it every child (`REQUEST_CANCEL`).

        A child that failed for good is the lead's result to read when the
        cause is an outage, a timeout or our own bug, as on the
        in-process path. A tenant's configuration fault still ends the turn."""
        name = str(delegate.get("member", ""))
        call_id = str(delegate.get("call_id", ""))
        step = MemberStep(
            name=name, call_id=call_id, brief=str(delegate.get("brief", "")), lead_turn=turns
        )
        child_id = f"{workflow.info().workflow_id}:m:{turns}:{call_id}"
        start_turns, resume, generation = 0, None, 0
        async with member_task_gate(self._member_locks, crew, name), gate:
            while True:
                try:
                    reply: dict[str, Any] = await workflow.execute_child_workflow(
                        CrewMemberWorkflow.run,
                        CrewMemberInput(
                            run=member_run(inp),
                            member=step,
                            thread_id=member_thread_id(inp, crew, name, turns, call_id),
                            # The delegation's own limit; None in a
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
        """Run one `code_run` call and return what the parked segment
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
        """Run one `run_pipeline` call and return the value the parked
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
        if _budget_cancelled(child):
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

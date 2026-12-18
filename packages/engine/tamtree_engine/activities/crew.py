"""Crew activities: `load_crew` and `run_crew_segment`.

The segment itself runs on the deepagents harness behind the
`SegmentRunner` seam (rule 3 keeps deepagents/langchain inside
`packages/ai`); this module owns everything Temporal-shaped — payload
validation, the per-workspace heavy-activity cap, heartbeating, and
the delegation-trace `run_steps` writes.
"""

import asyncio
import base64
import hashlib
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from tamtree_exec.code_run_policy import check_code
from tamtree_kernel import FlowDefinition
from tamtree_kernel.errors import TamtreeRunError
from tamtree_kernel.events import AwaitingHumanEvent, MessageStatusEvent
from tamtree_kernel.ids import uuid7
from tamtree_kernel.tools import accepts_binary_store
from tamtree_plugin_sdk import BinaryRef, Item, ToolLimits, ToolSpec
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tamtree_engine.activities.boundary import (
    run_error_boundary,
    worker_misconfigured,
)
from tamtree_engine.models import (
    ClaimedReply,
    CollectPipelineCallInput,
    CrewRunInput,
    CrewSegmentInput,
    CrewSpec,
    ExtractUserMemoryInput,
    FinalizeConversationInput,
    HumanMessage,
    ParkCrewForHumanInput,
    PipelineCallPlan,
    PipelineCallResult,
    PreparePipelineCallInput,
    PrivacyEraseInput,
    RecordSegmentUsageInput,
    ResumeCrewFromHumanInput,
    RunCodeToolInput,
    RunToolInput,
    SegmentResult,
    StepRecord,
    TakeTurnInputInput,
)
from tamtree_engine.runtime import RuntimeContext
from tamtree_engine.stores import (
    SegmentRunner,
    crew_fs_key,
    crew_member_fs_key,
    draft_definition_key,
    member_reply_key,
    nested_trigger_input_key,
    run_scratch_key,
    step_output_key,
    tool_result_key,
)

__all__ = ["TOOL_RESULT_INLINE_BYTES", "CrewActivities", "WorkspaceHeavyLimiter"]

#: Crew step mode S3: a `run_tool` result larger than this goes to the object
#: store, and only its key rides workflow history ("Scale" in the plan).
TOOL_RESULT_INLINE_BYTES = 32 * 1024
#: How often `run_tool` heartbeats while its tool runs.
_TOOL_HEARTBEAT_EVERY_S = 10.0


async def _heartbeat_while_running() -> None:
    while True:
        activity.heartbeat()
        await asyncio.sleep(_TOOL_HEARTBEAT_EVERY_S)


def _queue_wait_ms(info: Any) -> int | None:
    """How long the attempt waited on its queue (S3 metrics)."""
    scheduled = getattr(info, "current_attempt_scheduled_time", None)
    if scheduled is None:
        return None
    return max(0, int((datetime.now(UTC) - scheduled).total_seconds() * 1000))


def _reservation_key(inp: CrewSegmentInput) -> str:
    """A step's reservation key: its usage key under the crew's prefix
    (`crew-usage:<scope><seq>`, the scope naming a member's delegation), so a
    retried attempt replaces its own hold."""
    member = inp.member
    scope = f"m:{member.lead_turn}:{member.call_id}:" if member is not None else ""
    return f"{inp.run.step_prefix}crew-usage:{scope}{inp.segment_seq}"


class _RunBinaryPutter:
    """The `BinaryPutter` a `run_tool` call writes binary through: this run's
    scratch folder, the same keys the in-process crew path mints."""

    def __init__(self, store: Any, workspace_id: str, run_id: str) -> None:
        self._store = store
        self._workspace_id = workspace_id
        self._run_id = run_id

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef:
        binary_id = str(uuid7())
        key = run_scratch_key(self._workspace_id, self._run_id, binary_id)
        await self._store.put_bytes(key, data)
        return BinaryRef(
            id=binary_id,
            file_name=file_name,
            mime_type=mime_type,
            size_bytes=len(data),
            storage_key=key,
        )


# Manifest kind that marks the crew's Agent root node (cluster pattern).
_AI_ROOT_KIND = "ai_root"

# `code_run`: limits the platform fixes. Neither the author nor the model
# can change them, and the network is off at every level.
CODE_RUN_LIMITS = ToolLimits(network="off", timeout_s=30, memory_mb=256)
CODE_RUN_MAX_CONCURRENT = 2  # per workspace, on this worker
CODE_RUN_MAX_FILES_BYTES = 10 * 1024 * 1024
#: What goes back to the model and into workflow history. Past this the
#: result is replaced by a note to write it to ./out/ instead.
CODE_RUN_MAX_RESULT_BYTES = 256 * 1024
_CODE_RUN_SPEC = ToolSpec(id="code_run", kind="code", entrypoint="code_run")
CODE_RUN_OFF = (
    "Running code is switched off for this workspace, so code_run can't run. Tell"
    " the user an admin can allow it in workspace settings."
)
CODE_RUN_UNAVAILABLE = "code_run isn't available on this deployment."

#: Crew economy (2026-11-11): how many steps one delegation may take
#: by default; its last step is asked to answer. No authoring surface yet.
MEMBER_MAX_TURNS = 12

#: Crew economy: a call is held at this many times the most the agent has
#: written in one step of the run (the harness keeps its own floor).
OUTPUT_ALLOWANCE_FACTOR = 1.25


def _trigger_item(value: dict[str, Any] | str | None) -> dict[str, Any]:
    """Wrap a `run_pipeline` tool argument as the child pipeline's trigger
    Item (trigger-input shape). A dict becomes the item payload; a
    string is carried under `text`; None is an empty payload."""
    if isinstance(value, dict):
        payload: dict[str, Any] = value
    elif isinstance(value, str):
        payload = {"text": value}
    else:
        payload = {}
    return Item.model_validate({"json": payload}).model_dump(mode="json", by_alias=True)


_log = logging.getLogger(__name__)


class WorkspaceHeavyLimiter:
    """Per-workspace fairness: at most `cap` concurrent heavy
    activities per workspace on this worker. Over-cap fails fast with a
    retryable `WorkspaceBusyError` so the attempt lands back on the queue
    instead of holding a worker slot."""

    def __init__(self, cap: int) -> None:
        self._cap = cap
        self._active: dict[str, int] = {}

    def acquire(self, workspace_id: str) -> None:
        if self._active.get(workspace_id, 0) >= self._cap:
            raise ApplicationError(
                f"workspace {workspace_id} is at its heavy-activity cap ({self._cap})",
                type="WorkspaceBusyError",
            )
        self._active[workspace_id] = self._active.get(workspace_id, 0) + 1

    def release(self, workspace_id: str) -> None:
        remaining = self._active.get(workspace_id, 0) - 1
        if remaining <= 0:
            self._active.pop(workspace_id, None)
        else:
            self._active[workspace_id] = remaining


class CrewActivities:
    """Class-based activities receiving the boot-time RuntimeContext."""

    def __init__(self, ctx: RuntimeContext) -> None:
        self._ctx = ctx
        self._code_limiter = WorkspaceHeavyLimiter(CODE_RUN_MAX_CONCURRENT)

    def _runner(self) -> SegmentRunner:
        if self._ctx.crew is None:
            raise worker_misconfigured("a crew segment runner")
        return self._ctx.crew

    async def _definition(self, run: CrewRunInput) -> FlowDefinition:
        """Same snapshot rule as the pipeline: draft runs read the
        definition snapshotted at run creation, published runs the pinned
        version."""
        if run.flow_version == 0:
            if self._ctx.object_store is None:
                raise worker_misconfigured("an object store")
            data = await self._ctx.object_store.get_json(
                draft_definition_key(run.workspace_id, run.run_id)
            )
            if data is None:
                raise ApplicationError(
                    f"draft run {run.run_id} has no definition snapshot", non_retryable=True
                )
            return FlowDefinition.model_validate(data)
        if self._ctx.flows is None:
            raise worker_misconfigured("a flow provider")
        return await self._ctx.flows.load(run.workspace_id, run.flow_id, run.flow_version)

    @activity.defn
    @run_error_boundary(hint="flow_definition")
    async def load_crew(self, run: CrewRunInput) -> CrewSpec:
        """Loop-control knobs from the crew flow's Agent root node
        params; everything harness-shaped is re-read activity-side inside
        `run_crew_segment` (refs-not-payloads)."""
        definition: FlowDefinition = await self._definition(run)
        manifests = {name: impl.manifest for name, impl in self._ctx.registry.nodes().items()}
        root = next(
            (
                node
                for node in definition.nodes
                if (manifest := manifests.get(node.type)) is not None
                and manifest.kind == _AI_ROOT_KIND
            ),
            None,
        )
        if root is None:
            # The tenant's flow, and only they can fix it — so it keeps its
            # domain detail all the way to the run banner.
            raise TamtreeRunError.of(
                "workflow.missing_agent_root", f"crew flow {run.flow_id} has no Agent root node"
            )
        knobs: dict[str, Any] = {
            key: root.params[key]
            for key in (
                "max_iterations",
                "segment_max_turns",
                "human_input_timeout_s",
                "timeout_default",
                "max_cost_usd",
                "on_max_iterations",
                "on_human_timeout",
                "member_threads",
            )
            if root.params.get(key) not in (None, "")
        }
        if run.max_cost_usd is not None:  # A Crew step's own cap wins
            knobs["max_cost_usd"] = run.max_cost_usd
        if definition.settings.error_flow_id:  # Flow-level on-failure handler
            knobs["error_flow_id"] = definition.settings.error_flow_id
        # A step's member children run at most this many at once.
        knobs["max_parallel_members"] = max(1, self._ctx.settings.ws_max_concurrent_heavy)
        # Crew economy: a delegation's own step limit, never above the
        # crew's. Set here, an activity result, so the workflow never reads a
        # default of its own (replay-safe).
        knobs["member_max_turns"] = min(
            MEMBER_MAX_TURNS, int(knobs.get("max_iterations", CrewSpec().max_iterations))
        )
        # A nested crew-as-node shares the parent run row, already
        # `running` — the parent owns its lifecycle, so skip the transition.
        if not run.nested and self._ctx.runs is not None:  # queued -> running; retry no-op
            await self._ctx.runs.transition_run(run.workspace_id, run.run_id, "running")
        return CrewSpec.model_validate(knobs)

    @activity.defn
    @run_error_boundary
    async def run_crew_segment(self, inp: CrewSegmentInput) -> SegmentResult:  # noqa: C901
        """One harness segment — up to `turn_budget` turns, returning
        on final answer, interrupt, or budget. Retry-safe: the harness
        resumes from the last `TenantCheckpointer` checkpoint.

        Crew segment resilience: every attempt's spend is ledgered as that
        attempt's rows. The harness heartbeats its usage rows so far; an
        attempt that fails while alive records the last of them itself, and
        one that died (a heartbeat timeout) is recorded by the next attempt
        from Temporal's last heartbeat details — or, after the final attempt,
        by the workflow (`record_segment_usage`)."""
        workspace_id = inp.run.workspace_id
        attempt = activity.info().attempt
        if attempt > 1:
            await self._record_heartbeat_usage(inp, activity.info().heartbeat_details)
        if inp.run.input_message_id is not None and self._ctx.runs is not None:
            # Chat midturn message: this turn was started to answer one
            # message. Claim it before the model runs; if it was cancelled,
            # expired or answered elsewhere meanwhile, there is nothing to do.
            delivered = await self._ctx.runs.deliver_message(
                workspace_id,
                inp.run.conversation_id,
                inp.run.input_message_id,
                run_id=inp.run.run_id,
            )
            if not delivered:
                return SegmentResult(kind="turn_budget", turns_used=0, superseded=True)
            await self._delivered(inp.run, inp.run.input_message_id)
        # Resolve prompt capture here, in the activity — never in a
        # workflow body, and never at boot, so a workspace that toggles
        # it on sees it from the next segment. Simulate runs (eval fan-out,
        # editor preview) are excluded: a suite can fan out to hundreds of them
        # and their prompts are reproducible from the case, so capturing them
        # would only bloat storage.
        capture = False
        if self._ctx.traces is not None and not inp.run.simulate:
            capture = await self._ctx.traces.capture_prompts_enabled(workspace_id)
        traced = inp.model_copy(update={"capture_prompts": capture})
        if inp.max_cost_usd is not None:
            # Refuse to start a segment the run cannot afford, and tell
            # the harness what is left so it stops mid-segment at the cap.
            spent = await self._spent_usd(inp)
            if spent >= inp.max_cost_usd:
                return SegmentResult(kind="cost_cap", turns_used=0, cost_capped=True)
            traced = traced.model_copy(update={"cost_budget_usd": inp.max_cost_usd - spent})
        if self._ctx.runs is not None:
            # Answer delivery: the run's spend before this attempt — its
            # earlier segments, and the attempts recorded above — so the live
            # figure is the run's. Read here, not in the workflow.
            usage_base = await self._ctx.runs.usage_totals(workspace_id, inp.run.run_id)
            traced = traced.model_copy(update={"usage_base": usage_base})
        last_usage: list[dict[str, Any]] = []

        def beat(*details: Any) -> None:
            # Stamped with the attempt, so the next one ledgers them as this
            # attempt's spend — never as its own, and never twice.
            for detail in details:
                last_usage[:] = detail.get("usage_steps", [])
            activity.heartbeat(*({**detail, "attempt": attempt} for detail in details))

        # Crew step mode: each model call holds its estimate against the
        # cap before it is made, so agents running at once cannot all spend
        # past it. The step's usage rows settle the hold, which is then dropped.
        reservation = _reservation_key(inp) if self._reserves(inp) else None
        if reservation is not None and self._ctx.runs is not None:
            # Crew economy: size each call's hold from what this agent has
            # actually written, not a flat 4,096 tokens.
            largest = await self._ctx.runs.largest_output_tokens(
                workspace_id,
                inp.run.run_id,
                member=inp.member.name if inp.member is not None else None,
            )
            if largest:
                traced = traced.model_copy(
                    update={"output_allowance": math.ceil(largest * OUTPUT_ALLOWANCE_FACTOR)}
                )
        extra: dict[str, Any] = {}
        if reservation is not None:
            extra["reserve"] = self._reserver(inp, reservation)
        # A step (one model call) is not held to the per-worker cap. A
        # rejection used one of the step's three attempts, so a workspace with
        # two crews delegating at once failed turns (the H-6 load test).
        # Steps are spread by the workspace `fairness_key` instead.
        try:
            result = await self._runner().run_segment(
                traced.model_dump(mode="json"), heartbeat=beat, **extra
            )
        except BaseException:
            # Alive but failing (a stall, an error, a Stop): this attempt's
            # spend so far is its own to record.
            await self._record_usage_safely(inp, last_usage, attempt)
            await self._release_safely(inp, reservation)
            raise
        await self._record_steps(inp, result.pop("steps", []) or [], attempt)
        await self._release_safely(inp, reservation)
        segment = SegmentResult.model_validate(result)
        segment = await self._member_reply_by_ref(inp, segment)
        if self._ctx.runs is not None and await self._ctx.runs.budget_exceeded(workspace_id):
            # Kill-switch: the segment's usage step just ledgered — the
            # workflow cancels at this boundary instead of looping on.
            segment = segment.model_copy(update={"budget_exceeded": True})
        if inp.max_cost_usd is not None and (
            segment.kind == "cost_cap" or await self._spent_usd(inp) >= inp.max_cost_usd
        ):
            # Read back from the ledger rather than trusted from the
            # harness, so a pipeline-as-tool child's rows count as well.
            segment = segment.model_copy(update={"cost_capped": True})
        return segment

    def _reserves(self, inp: CrewSegmentInput) -> bool:
        """Reservations hold only under a cap."""
        return inp.max_cost_usd is not None and self._ctx.runs is not None

    def _reserver(self, inp: CrewSegmentInput, key: str) -> Callable[[float], Awaitable[bool]]:
        runs = self._ctx.runs
        cap = float(inp.max_cost_usd or 0)
        assert runs is not None  # `_reserves` checked it

        async def reserve(amount_usd: float) -> bool:
            return await runs.reserve_cost(
                inp.run.workspace_id,
                inp.run.run_id,
                key,
                amount_usd,
                cap_usd=cap,
                step_prefix=inp.run.step_prefix,
            )

        return reserve

    async def _release_safely(self, inp: CrewSegmentInput, key: str | None) -> None:
        """Drop the step's hold once its spend is recorded. Best-effort:
        a hold left behind is replaced by the step's retry (same key) and
        stops counting when the run ends."""
        if key is None or self._ctx.runs is None:
            return
        try:
            await self._ctx.runs.release_cost(inp.run.workspace_id, inp.run.run_id, key)
        except Exception:
            _log.warning("crew step %s kept its cost reservation", key, exc_info=True)

    async def _member_reply_by_ref(
        self, inp: CrewSegmentInput, segment: SegmentResult
    ) -> SegmentResult:
        """A member's final reply over `TOOL_RESULT_INLINE_BYTES` goes to
        the object store, and only its key rides workflow history."""
        store = self._ctx.object_store
        member = inp.member
        answer = segment.answer or ""
        if (
            member is None
            or store is None
            or segment.kind != "final_answer"
            or len(answer.encode()) <= TOOL_RESULT_INLINE_BYTES
        ):
            return segment
        key = member_reply_key(
            inp.run.workspace_id, inp.run.run_id, member.lead_turn, member.call_id
        )
        await store.put_json(key, {"reply": answer})
        return segment.model_copy(update={"answer": None, "answer_ref": key})

    async def _record_steps(
        self, inp: CrewSegmentInput, raws: list[dict[str, Any]], attempt: int
    ) -> None:
        if self._ctx.runs is None:
            return
        for raw in raws:
            record = StepRecord.model_validate(raw).model_copy(update={"attempt": attempt})
            if inp.run.step_prefix:
                # Nested crew-as-node: namespace the delegation/usage steps
                # so they land on the parent run's ledger without colliding
                # with the parent's own step ids.
                record = record.model_copy(update={"node_id": inp.run.step_prefix + record.node_id})
            await self._ctx.runs.record_step(record)

    async def _record_usage_safely(
        self, inp: CrewSegmentInput, raws: list[dict[str, Any]], attempt: int
    ) -> None:
        """Ledger an attempt's usage rows on the way out of a failure. Never
        raises: the failure being reported matters more than its bookkeeping."""
        try:
            await self._record_steps(inp, raws, attempt)
        except Exception:
            _log.warning(
                "could not ledger usage of failed crew segment %s attempt %s (run %s)",
                inp.segment_seq,
                attempt,
                inp.run.run_id,
                exc_info=True,
            )

    async def _record_heartbeat_usage(self, inp: CrewSegmentInput, details: Any) -> None:
        """The usage an earlier attempt heartbeated before it died. Its rows
        carry that attempt's number, so the ledger's per-attempt guard makes a
        second recording of the same details (attempt 3 still seeing attempt
        1's, if 2 never beat) a no-op rather than double spend."""
        for detail in details or ():
            if isinstance(detail, dict) and isinstance(detail.get("attempt"), int):
                await self._record_steps(inp, detail.get("usage_steps") or [], detail["attempt"])

    @activity.defn
    @run_error_boundary
    async def record_segment_usage(self, inp: RecordSegmentUsageInput) -> None:
        """Ledger what a segment's dead final attempt had spent, from the
        heartbeat details the workflow read off its timeout."""
        await self._record_heartbeat_usage(inp.segment, inp.details)

    async def _spent_usd(self, inp: CrewSegmentInput) -> float:
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        return await self._ctx.runs.spent_usd(
            inp.run.workspace_id, inp.run.run_id, step_prefix=inp.run.step_prefix
        )

    @activity.defn
    @run_error_boundary
    async def finalize_conversation(self, inp: FinalizeConversationInput) -> None:
        """Clear `conversations.current_workflow_id` at workflow end.
        Compare-and-swap on the workflow id (the store enforces it) so a
        successor workflow's pointer is never clobbered; idempotent under
        at-least-once retries."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        await self._ctx.runs.clear_conversation(
            inp.workspace_id, inp.conversation_id, workflow_id=inp.workflow_id
        )

    async def _delivered(self, run: CrewRunInput, message_id: str) -> None:
        """`message_status`: this run has the message, so a client showing
        it as **Queued** can stop. Best-effort, like every lifecycle event."""
        if self._ctx.events is None:
            return
        await self._ctx.events.publish(
            MessageStatusEvent(
                run_id=run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                message_id=message_id,
                status="delivered",
                answered_by=run.run_id,
            ),
            workspace_id=run.workspace_id,
        )

    @activity.defn
    @run_error_boundary
    async def take_turn_input(self, inp: TakeTurnInputInput) -> HumanMessage | None:
        """(design): the Update-with-Start that opened this turn didn't
        deliver its message within the first-input wait, so read it from
        Postgres, which always has it. None: the turn has nothing to answer."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        if inp.run.input_message_id is None:
            return None
        taken = await self._ctx.runs.take_message(
            inp.run.workspace_id,
            inp.run.conversation_id,
            inp.run.input_message_id,
            run_id=inp.run.run_id,
        )
        if taken is not None:
            await self._delivered(inp.run, inp.run.input_message_id)
        return taken

    @activity.defn
    @run_error_boundary
    async def advance_conversation(self, inp: FinalizeConversationInput) -> str | None:
        """Chat midturn message, in place of `finalize_conversation` at
        every ending of a chat turn — success, failure, budget cancel and a
        person's Stop (a stopped turn doesn't take the queue with it).
        Starts the conversation's oldest queued turn on this worker's own
        Temporal client, or clears the pointer when nothing waits. The same
        compare-and-swap on the workflow id makes a retry a no-op."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        return await self._ctx.runs.advance_conversation(
            inp.workspace_id,
            inp.conversation_id,
            workflow_id=inp.workflow_id,
            temporal=activity.client(),
        )

    @activity.defn
    @run_error_boundary
    async def extract_user_memory(self, inp: ExtractUserMemoryInput) -> None:
        """Summarize durable facts about the end user from the finished
        conversation and write them as scope=user memories. Runs after the run
        is already terminal (fired from `_finish`), so it must not fail the
        run — the runner swallows every error internally."""
        await self._runner().extract_memory(inp.model_dump(mode="json"))

    @activity.defn
    @run_error_boundary
    async def erase_threads(self, inp: PrivacyEraseInput) -> None:
        """Delete the subject's thread-store checkpoints on the ai-worker."""
        await self._runner().erase_threads(inp.workspace_id, inp.conversation_ids)

    # -- Crew-as-node human wait -----------------------------------

    @staticmethod
    def _crew_node_id(run: CrewRunInput) -> str:
        """The crew node's id in the parent pipeline. The step prefix is
        dot-terminated and composed across nesting levels (`"a.send."`), so the
        last non-empty segment is this node."""
        return run.step_prefix.rstrip(".").rsplit(".", 1)[-1]

    @activity.defn
    @run_error_boundary
    async def park_crew_for_human(self, inp: ParkCrewForHumanInput) -> ClaimedReply | None:
        """Make a crew-as-node's human wait visible and addressable.

        The pipeline's own approval gate has done this since Phase 4
        (`park_for_approval`); the crew branch only ever emitted the harness's
        payload-less event, which is why a parked crew node read as a run that
        was merely still "Running" with nothing in the tree to click.

        Two writes, matching that gate: the shared run row moves to
        `awaiting_human` so `POST /runs/{id}/human` passes its status check,
        and the event carries `workflow_id` — *this* crew execution, not the
        parent — so the reply is signalled to the workflow actually holding the
        interrupt. The node's step row is already open; `stage_crew_input`
        wrote it on the way in, where the parent's node ordering is known.

        Top-level crews (chat) are untouched: they have a conversation to reply
        on, and their run-row lifecycle is the conversation router's.

        Chat midturn message: a chat crew asking a question takes the
        message already waiting in its conversation's queue, if any, as the
        reply (`ClaimedReply`) — the person sent it while the crew was still
        working, which before the queue was exactly what answered this park.
        Not for an approval gate: a waiting message is not a verdict.
        """
        if not inp.run.nested:
            if inp.kind != "input" or self._ctx.runs is None:
                return None
            claimed = await self._ctx.runs.claim_queued_reply(
                inp.run.workspace_id, inp.run.conversation_id, run_id=inp.run.run_id
            )
            if claimed is not None:
                await self._delivered(inp.run, claimed.message_id)
            return claimed
        if self._ctx.runs is not None:
            await self._ctx.runs.transition_run(
                inp.run.workspace_id, inp.run.run_id, "awaiting_human"
            )
        if self._ctx.events is not None:
            await self._ctx.events.publish(
                AwaitingHumanEvent(
                    run_id=inp.run.run_id,
                    seq=0,
                    ts=datetime.now(UTC),
                    kind=inp.kind,
                    prompt=inp.prompt,
                    payload={
                        "node_id": self._crew_node_id(inp.run),
                        "step_id": inp.run.step_prefix.rstrip("."),
                        "workflow_id": inp.workflow_id,
                        "pending_tool": inp.pending_tool,
                    },
                ),
                workspace_id=inp.run.workspace_id,
            )
        return None

    @activity.defn
    @run_error_boundary
    async def resume_crew_from_human(self, inp: ResumeCrewFromHumanInput) -> None:
        """The reply landed (or the wait timed out) — put the shared
        run row back to `running` so the rest of the pipeline reads as live
        again. Idempotent: the validator no-ops a repeat.

        Chat midturn message: a reply that came as the `send_human_input`
        Update is marked delivered to this run first."""
        if self._ctx.runs is None:
            return
        if inp.message_id is not None and await self._ctx.runs.deliver_message(
            inp.run.workspace_id,
            inp.run.conversation_id,
            inp.message_id,
            run_id=inp.run.run_id,
        ):
            await self._delivered(inp.run, inp.message_id)
        if not inp.run.nested:
            return
        await self._ctx.runs.transition_run(inp.run.workspace_id, inp.run.run_id, "running")

    # -- Pipeline-as-tool ------------------------------------------

    @activity.defn
    @run_error_boundary
    async def prepare_pipeline_call(self, inp: PreparePipelineCallInput) -> PipelineCallPlan:
        """Resolve + stage one `run_pipeline` tool call. Pin the
        referenced pipeline flow to its published version and queue, compose
        the child's step prefix from the crew's turn ordinal (deterministic,
        strictly increasing → unique per call), and stage the tool arguments
        as the child's trigger input. An unpublished flow returns an `error`
        the crew hands back to the agent — never a failed run."""
        if self._ctx.flows is None:
            raise worker_misconfigured("a flow provider")
        published = await self._ctx.flows.resolve_published(inp.run.workspace_id, inp.flow_id)
        if published is None:
            return PipelineCallPlan(
                flow_id=inp.flow_id,
                error=f"no published pipeline flow {inp.flow_id!r} to call",
            )
        step_prefix = f"{inp.run.step_prefix}pipe{inp.ordinal}."
        if self._ctx.object_store is not None:
            await self._ctx.object_store.put_json(
                nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, step_prefix),
                {"main": [_trigger_item(inp.input)]},
            )
        return PipelineCallPlan(
            flow_id=inp.flow_id,
            flow_version=published.version,
            task_queue=published.task_queue,
            step_prefix=step_prefix,
        )

    @activity.defn
    @run_error_boundary
    async def collect_pipeline_call(self, inp: CollectPipelineCallInput) -> PipelineCallResult:
        """Read the child pipeline's result for the resuming segment: the
        "main" items of the last node (in stored order) that produced an
        output doc under the call's prefix — empty when nothing was emitted."""
        if self._ctx.object_store is None or self._ctx.flows is None:
            return PipelineCallResult()
        definition = await self._ctx.flows.load(
            inp.run.workspace_id, inp.call.flow_id, inp.call.flow_version
        )
        for node_id in reversed(definition.nodes_in_order):
            key = step_output_key(
                inp.run.workspace_id, inp.run.run_id, inp.call.step_prefix + node_id
            )
            doc = await self._ctx.object_store.get_json(key)
            if isinstance(doc, dict) and doc.get("main"):
                return PipelineCallResult(output_ref=key, output=list(doc["main"]))
        return PipelineCallResult()

    # -- crew step mode S3: run_tool -------------------------------------

    @activity.defn
    @run_error_boundary
    async def run_tool(self, inp: RunToolInput) -> dict[str, Any]:
        """Run one parked tool call through the `ToolRuntime` and
        return what the call resumes with: `{"ok", "output", "error",
        "deduplicated", "binary"}`, or `{"ok": true, "output_ref"}` when the
        result is over `TOOL_RESULT_INLINE_BYTES` (refs-not-payloads).

        A failure the runtime reports (`ok: false`) is an ordinary result: the
        model reads it, as on the in-process path. An exception fails the
        attempt, and the workflow decides from the tool's retry class whether
        another is made. A heartbeat runs beside the call for as long as it
        takes, because a blocking call cannot heartbeat itself."""
        if self._ctx.tool_runtime is None:
            raise worker_misconfigured("a tool runtime")
        run = inp.run
        spec = ToolSpec.model_validate(inp.spec)
        runtime = self._ctx.tool_runtime
        store = self._ctx.object_store
        extra: dict[str, Any] = {}
        if store is not None and accepts_binary_store(type(runtime)):
            extra["binary_store"] = _RunBinaryPutter(store, run.workspace_id, run.run_id)
        started = time.monotonic()
        beating = asyncio.create_task(_heartbeat_while_running())
        try:
            result = await runtime.execute(
                spec,
                inp.input,
                workspace_id=run.workspace_id,
                idempotency_key=inp.idempotency_key,
                limits=ToolLimits.model_validate(inp.limits),
                **extra,
            )
        finally:
            beating.cancel()
        info = activity.info()
        _log.info(
            "run_tool done",
            extra={
                "tool": spec.id,
                "run_id": run.run_id,
                "workspace_id": run.workspace_id,
                "attempt": info.attempt,
                "ok": result.ok,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "queue_wait_ms": _queue_wait_ms(info),
            },
        )
        outcome: dict[str, Any] = {
            "ok": result.ok,
            "output": result.output,
            "error": result.error,
            "deduplicated": result.deduplicated,
            "binary": {
                name: ref.model_dump(mode="json") for name, ref in (result.binary or {}).items()
            },
        }
        if store is not None and len(json.dumps(outcome, default=str)) > TOOL_RESULT_INLINE_BYTES:
            key = tool_result_key(run.workspace_id, run.run_id, inp.idempotency_key, inp.call_id)
            await store.put_json(key, outcome)
            return {"ok": result.ok, "output_ref": key}
        return outcome

    # -- Code_run ------------------------------------------------------

    @activity.defn
    @run_error_boundary
    async def run_code_tool(self, inp: RunCodeToolInput) -> dict[str, Any]:
        """Run one `code_run` call and return what the parked segment resumes
        with: `{"ok", "result", "output", "files_written", "duration_ms"}` or
        `{"ok": false, "error", ...}`. Dispatched to `tq-default`, so the code
        runs on engine-workers beside Code steps, never in the ai-worker that
        holds the provider keys.

        Every check is made here again, whatever the harness did: the
        deployment and the workspace switch (turning it off stops a running
        crew's next call), and the static pre-check. Each call, refused or
        run, is recorded on a `crew.code_run` step with the code itself."""
        run = inp.run
        workspace_id = run.workspace_id
        started = datetime.now(UTC)
        refusal: str | None = None
        if not self._ctx.settings.code_run_available or self._ctx.tool_runtime is None:
            refusal = CODE_RUN_UNAVAILABLE
        elif self._ctx.runs is None or not await self._ctx.runs.agents_may_run_code(workspace_id):
            refusal = CODE_RUN_OFF
        else:
            refusal = check_code(inp.code)
        files: dict[str, str] = {}
        if refusal is None:
            files, refusal = await self._code_run_files(_code_run_fs_key(inp), inp.files)
        if refusal is not None:
            outcome: dict[str, Any] = {"ok": False, "error": refusal, "refused": True}
            await self._record_code_run(inp, outcome, started)
            return outcome
        self._code_limiter.acquire(workspace_id)
        try:
            result = await self._ctx.tool_runtime.execute(  # type: ignore[union-attr]
                _CODE_RUN_SPEC,
                {
                    "code": inp.code,
                    "language": "python",
                    "data": inp.data,
                    "code_run": {"files": files},
                    # Stricter than a Code step: no network namespace, no run,
                    # outside a dev machine.
                    "require_netns": not self._ctx.settings.dev_mode,
                },
                workspace_id=workspace_id,
                idempotency_key=None,
                limits=CODE_RUN_LIMITS,
            )
        finally:
            self._code_limiter.release(workspace_id)
        output = result.output or {}
        logs = output.get("logs") or []
        if not result.ok:
            outcome = {"ok": False, "error": result.error or "the code failed", "output": logs}
            if output.get("error_line"):
                outcome["line"] = output["error_line"]
        else:
            written = await self._save_code_run_files(
                _code_run_fs_key(inp), output.get("files_written") or {}
            )
            value = output.get("result")
            if len(json.dumps(value, default=str)) > CODE_RUN_MAX_RESULT_BYTES:
                value = "[result over 256 KB: write large output to a file in ./out/ instead]"
            outcome = {
                "ok": True,
                "result": value,
                "output": logs,
                "files_written": written,
            }
        outcome["duration_ms"] = result.duration_ms
        await self._record_code_run(inp, outcome, started)
        return outcome

    async def _code_run_files(
        self, key: str, names: list[str]
    ) -> tuple[dict[str, str], str | None]:
        """The named scratch files as {relative path: text}, or why not. Read
        from the crew's scratch filesystem doc, which the segment persisted
        before it parked. The scratch filesystem holds text; a file stored
        base64 is decoded and staged as UTF-8 text."""
        if not names:
            return {}, None
        if self._ctx.object_store is None:
            raise worker_misconfigured("an object store")
        doc = await self._ctx.object_store.get_json(key)
        stored: dict[str, Any] = doc if isinstance(doc, dict) else {}
        files: dict[str, str] = {}
        total = 0
        for name in names:
            path = "/" + str(name).lstrip("/")
            data = stored.get(path)
            if not isinstance(data, dict):
                return {}, f"There's no scratch file {path}."
            content = data.get("content")
            text = "\n".join(content) if isinstance(content, list) else str(content or "")
            if data.get("encoding") == "base64":
                text = base64.b64decode(text).decode("utf-8", errors="replace")
            total += len(text.encode("utf-8"))
            if total > CODE_RUN_MAX_FILES_BYTES:
                return {}, "The files passed to code_run are over 10 MB in total."
            files[path.lstrip("/")] = text
        return files, None

    async def _save_code_run_files(self, key: str, written: dict[str, str]) -> list[str]:
        """Write what the code left in ./out/ back to the scratch filesystem
        under `/out/`, and return the paths the model can read them at. The
        doc is the calling agent's own (a member has one per delegation),
        and its step is parked, so nothing else writes it meanwhile."""
        if not written:
            return []
        if self._ctx.object_store is None:
            raise worker_misconfigured("an object store")
        doc = await self._ctx.object_store.get_json(key)
        stored: dict[str, Any] = dict(doc) if isinstance(doc, dict) else {}
        now = datetime.now(UTC).isoformat()
        paths = []
        for name, text in written.items():
            path = f"/out/{name}"
            previous = stored.get(path)
            created = previous.get("created_at") if isinstance(previous, dict) else None
            stored[path] = {
                "content": text,
                "encoding": "utf-8",
                "created_at": created or now,
                "modified_at": now,
            }
            paths.append(path)
        await self._ctx.object_store.put_json(key, stored)
        return paths

    async def _record_code_run(
        self, inp: RunCodeToolInput, outcome: dict[str, Any], started: datetime
    ) -> None:
        """Layer 6: the call on a `crew.code_run` step — the code, its digest,
        input sizes and the outcome, in the step's output doc."""
        if self._ctx.runs is None or self._ctx.object_store is None:
            return
        run = inp.run
        node_id = f"{run.step_prefix}code_run:{inp.ordinal}"
        ref = step_output_key(run.workspace_id, run.run_id, node_id)
        await self._ctx.object_store.put_json(
            ref,
            {
                "main": [
                    {
                        "json": {
                            "code": inp.code,
                            "code_digest": hashlib.sha256(inp.code.encode()).hexdigest(),
                            "data_bytes": len(json.dumps(inp.data, default=str)),
                            "files": inp.files,
                            **{k: v for k, v in outcome.items() if k != "output"},
                        }
                    }
                ]
            },
        )
        await self._ctx.runs.record_step(
            StepRecord(
                run_id=run.run_id,
                workspace_id=run.workspace_id,
                node_id=node_id,
                node_type="crew.code_run",
                step_index=0,
                attempt=activity.info().attempt,
                status="succeeded" if outcome.get("ok") else "failed",
                output_ref=ref,
                duration_ms=int((datetime.now(UTC) - started).total_seconds() * 1000),
                error=None if outcome.get("ok") else {"message": str(outcome.get("error"))},
                logs=list(outcome.get("output") or []),
            )
        )


def _code_run_fs_key(inp: RunCodeToolInput) -> str:
    """The scratch doc a `code_run` call stages from and writes to: the
    member's own for a member's call (crew economy), else the lead's."""
    run = inp.run
    if inp.member_call_id is not None:
        return crew_member_fs_key(
            run.workspace_id, run.run_id, inp.member_lead_turn or 0, inp.member_call_id
        )
    return crew_fs_key(run.workspace_id, run.run_id)

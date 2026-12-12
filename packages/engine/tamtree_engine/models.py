"""§6.2/§6.3 workflow payloads — the only things that pass through Temporal
history (refs-not-payloads). Item payloads live in the object store behind
`StepResult.output_ref`; workflow code only ever branches on `StepResult`
fields.
"""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from tamtree_kernel.errors import RunError
from tamtree_plugin_sdk.items import BinaryRef

__all__ = [
    "KB_INGEST_RERUN_SIGNAL",
    "MAX_NESTING_DEPTH",
    "MAX_VARIABLES_BYTES",
    "MAX_VARIABLE_VALUE_BYTES",
    "TRUNCATION_MARKER",
    "ApprovalPark",
    "AsyncGuardrailInput",
    "AttachmentRef",
    "CallbackEvent",
    "CaseRunRefused",
    "CodePackageResolveFail",
    "CodePackageResolveInput",
    "CodePackageResolveResult",
    "CollectLoopIterationInput",
    "CollectPipelineCallInput",
    "ComposerTurnFail",
    "ComposerTurnInput",
    "ComposerTurnResult",
    "CrewMemberInput",
    "CrewRunInput",
    "CrewSegmentInput",
    "CrewSpec",
    "DeliveryRequest",
    "DigestAdded",
    "DigestEntry",
    "DigestKey",
    "DigestRelease",
    "DigestReleaseInput",
    "DigestSettings",
    "DigestSignal",
    "DigestStatus",
    "DigestSweepInput",
    "DigestSweepResult",
    "DigestWorkflowInput",
    "EmitOutputInput",
    "ErrorReport",
    "ErrorRunInput",
    "EvalCaseOutcome",
    "EvalCaseRunInput",
    "EvalPlan",
    "EvalRunInput",
    "EvalRunOutput",
    "EvaluateLoopConditionInput",
    "FinalizeConversationInput",
    "FinalizeEvalRunInput",
    "FinalizeLoopOutputInput",
    "FinalizeRunInput",
    "GuardrailDriftInput",
    "GuardrailDriftResult",
    "GuardrailDriftTarget",
    "GuardrailDriftTargets",
    "GuardrailDriftTickResult",
    "HumanDecision",
    "HumanKind",
    "HumanMessage",
    "IngestPlan",
    "IngestResult",
    "KbIngestComplete",
    "KbIngestFail",
    "KbIngestInput",
    "KbStrandedSweepInput",
    "KbStrandedSweepResult",
    "LoopCollected",
    "LoopFailure",
    "LoopStage",
    "MemberStep",
    "NodeRole",
    "NodeStepInput",
    "OnError",
    "ParkForApprovalInput",
    "PersistCrewNodeOutputInput",
    "PersistErrorOutputInput",
    "PersistSubflowNodeOutputInput",
    "PipelineCallPlan",
    "PipelineCallResult",
    "PlanEdge",
    "PlanNode",
    "PollFireInput",
    "PolledRunSpec",
    "PolledTrigger",
    "PreparePipelineCallInput",
    "PrepareWaitInput",
    "PrivacyEraseInput",
    "PublishedFlow",
    "RecordPollErrorInput",
    "ResumeFromApprovalInput",
    "ResumePurpose",
    "ResumeSignal",
    "ResumeStepInput",
    "ResumeTokenRecord",
    "ResumeTokenRequest",
    "ResumeTokenStatus",
    "ResumeTokenSweepInput",
    "ResumeTokenSweepResult",
    "ResumeValue",
    "RunCodeToolInput",
    "RunInput",
    "RunOptions",
    "RunOutput",
    "RunStatus",
    "RunToolInput",
    "ScheduleFireInput",
    "SearchReconcileInput",
    "SearchReconcileResult",
    "SegmentKind",
    "SegmentResult",
    "SkillScanFail",
    "SkillScanInput",
    "SkillScanResult",
    "StageLoopIterationInput",
    "StageSubflowInput",
    "StepMock",
    "StepRecord",
    "StepResult",
    "StepTestInput",
    "StepTestOutcome",
    "StepTestResult",
    "StepTestRun",
    "SubflowStage",
    "SuspensionInfo",
    "TriggeredRun",
    "UsageTotals",
    "WaitingStepInput",
    "WorkflowPlan",
    "capped_variables",
    "ingest_workflow_id",
]

RunStatus = Literal["succeeded", "failed", "cancelled"]
OnError = Literal["stop", "continue", "error_output"]
NodeRole = Literal["standard", "agent", "approval", "crew", "subflow", "loop", "wait"]
SegmentKind = Literal[
    "final_answer",
    "awaiting_human",
    "turn_budget",
    "pipeline_call",
    "code_run",
    "cost_cap",
    "tool_calls",
]

# P4.10: nesting levels a run may compose (pipeline → crew → pipeline → …).
# Each nested child appends one dot-terminated segment to `step_prefix`, so
# the load activities count dots to refuse runaway recursion (a crew calling
# a pipeline that embeds the calling crew would otherwise loop forever).
MAX_NESTING_DEPTH = 3
HumanKind = Literal["input", "approval"]  # §6.8 payload kinds
HumanDecision = Literal["approve", "edit", "reject", "respond"]
# What a segment resumes on (§6.8): a plain reply for `input`, a decision
# dict ({"decision", "message"?, "args"?}) for `approval`. Plain dicts —
# the harness seam speaks JSON, never langchain types (§20.2 rule 3).
ResumeValue = str | dict[str, Any] | None


class ScheduleFireInput(BaseModel):
    """One Temporal-Schedule fire (P3.3): the Schedule starts a
    `ScheduleFireWorkflow` with the flow coordinates — the run row is created
    by the fire's activity (§6.2: runs are created by the API/webhook/schedule,
    never inside workflow code).

    `trigger_id` (P12.2 TR10e) keys the fire's `trigger_state` health row. It is
    optional because Schedules created before TR10e carry a two-field payload:
    such a fire still runs, it just records no health until the flow is
    re-activated (registration is delete+recreate, so that refreshes the args).
    """

    flow_id: str
    workspace_id: str
    trigger_id: str | None = None


class PollFireInput(BaseModel):
    """One polling-trigger fire (P12.1 TR1): the Schedule starts a
    `PollFireWorkflow` with the trigger coordinates. The fire's activity fetches
    the endpoint, deduplicates against the durable cursor, and (only when there
    is something new) creates the run row — like `ScheduleFireInput` plus the
    `trigger_id` that keys the cursor/dedupe state."""

    trigger_id: str
    flow_id: str
    workspace_id: str


class PolledRunSpec(BaseModel):
    """One run a polling fire will create (P12.1 TR1). The activity pre-generates
    the run id (so it can persist the trigger items at `input_ref` *before* the
    admission transaction) and a per-run idempotency key
    (`poll:{workflow_id}:{index}`, workflow-derived so an activity retry
    reconstructs it without re-reading the advanced cursor). `batch` fire mode
    yields one spec; `per_item` yields one per new item (capped)."""

    run_id: str
    idempotency_key: str
    input_ref: str


class PolledTrigger(BaseModel):
    """A polling trigger's config + durable dedupe state, loaded together for
    one fire (P12.1 TR1). `config` carries the node params + credential refs;
    `cursor.baselined` marks that the first (no-backfill) poll has run."""

    config: dict[str, Any]
    enabled: bool
    cursor: dict[str, Any]
    seen_keys: list[str]


class RecordPollErrorInput(BaseModel):
    """Fail-soft health write (P12.1 TR1): after the poll activity exhausts its
    retries, the workflow records a **sanitized** message on `trigger_state`
    (never a raw exception/URL) so a broken trigger is visible without blocking
    other triggers, tenants, or the API (I8)."""

    fire: PollFireInput
    message: str


class PollSampleInput(BaseModel):
    """Version clarity D1b: one sample fetch of a polling trigger *on the draft*.
    `config` is the payload registration would store for the node
    (`triggers.trigger_config_payload`), built from the saved draft, so a sample
    and a live fire fetch the same way. There is no trigger row and no cursor:
    a sample has no `trigger_state` to read or to advance."""

    workspace_id: str
    config: dict[str, Any]


class PollSampleOutcome(BaseModel):
    """What one sample fetch found. `items` is what passed the trigger's filter,
    capped; `run_items` is what one run would start with (all of `items` in
    `batch` mode, the first in `per_item`). A failed fetch is an answer, not an
    exception: `error` carries the same sanitized message a live fire would
    record on the trigger's health row."""

    items: list[dict[str, Any]] = Field(default_factory=list)
    run_items: list[dict[str, Any]] = Field(default_factory=list)
    total: int = 0
    filtered_count: int = 0
    filter_error: str | None = None
    error: str | None = None


class TriggeredRun(BaseModel):
    """What `RunStore.create_triggered_run` hands back to the fire workflow:
    enough to start the `PipelineWorkflow` child on the flow's queue."""

    run_id: str
    flow_version: int
    task_queue: str


class DigestSettings(BaseModel):
    """A Digest Trigger's release rule, read from the *active* trigger row each
    time the workflow loops (R4: a republish changes it for the next item)."""

    flow_id: str
    trigger_id: str
    quiet_seconds: float
    max_wait_seconds: float
    max_items: int
    fire_mode: Literal["batch", "per_key_item"] = "batch"


class DigestKey(BaseModel):
    """What one `DigestWorkflow` collects for: a digest name and a key in a
    workspace. Keyed by the digest's *name*, never the trigger id, because
    republishing recreates trigger rows (D8)."""

    workspace_id: str
    digest_name: str
    key_hash: str


class DigestSignal(BaseModel):
    """`item_added`: only when, never what. The item itself is already a
    `digest_items` row (D2), so history stays small whatever the payload."""

    added_at: datetime


class DigestWorkflowInput(BaseModel):
    """`DigestWorkflow` argument. A release's idempotency key is
    `digest:{workflow_id}:{run_id}:{seq}:{index}`; `release_seq` is carried
    across Continue-As-New so the count reads on in history."""

    key: DigestKey
    release_seq: int = 0


class DigestStatus(BaseModel):
    """The workflow's view of its key, read from the database at the top of
    every loop. `settings` is None when no active Digest Trigger has this
    name — the workflow then ends and the rows wait for reactivation (D7)."""

    settings: DigestSettings | None
    count: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None


class DigestReleaseInput(BaseModel):
    key: DigestKey
    release_seq: int


class DigestRelease(BaseModel):
    """What one `release_digest` did. `runs` empty with `retry_after_s` set means
    admission refused the run (budget, quota, inactive flow) and nothing was
    claimed; empty with neither means there was nothing to release.
    `more_waiting` means the release hit `max_items` (D5) — the next one starts
    straight away, without waiting out the quiet period again."""

    runs: list[TriggeredRun] = Field(default_factory=list)
    flow_id: str | None = None
    retry_after_s: float | None = None
    more_waiting: bool = False


class DigestEntry(BaseModel):
    """One waiting `digest_items` row, as the release reads it."""

    id: str
    key: str
    payload: Any
    added_at: datetime


class DigestAdded(BaseModel):
    """`DigestStore.add`'s answer: where the item landed and the rule that will
    release it, so the step can report `releaseAt` without a second read."""

    position: int
    first_at: datetime
    settings: DigestSettings


class DigestSweepInput(BaseModel):
    """`DigestSweepWorkflow` argument (tamtree-system, hourly). A key whose
    oldest waiting item is older than its `max_wait + grace_s` lost its signal
    (D6) and is re-signalled; released rows older than `retention_days` are
    deleted."""

    grace_s: int = 600
    retention_days: int = 7
    max_per_workspace: int = 10_000


class DigestSweepResult(BaseModel):
    resignalled: int = 0
    deleted: int = 0


class RunInput(BaseModel):
    """§6.2: a workflow is started with only these four fields.

    P4.10 nesting: `step_prefix` is empty for a top-level run. A nested child
    (crew-as-node, pipeline-as-tool) shares the parent's run row and carries a
    dot-terminated prefix (`"support."`, `"pipe3."`, composed across levels)
    that namespaces its step records, output docs, and trigger doc — so child
    cost lands on the parent run's ledger and keys never collide. Nested
    workflows skip `finalize_run`/`finalize_conversation`: the parent owns
    the run row's terminal status.
    """

    run_id: str
    flow_id: str
    flow_version: int
    workspace_id: str
    step_prefix: str = ""
    # P7.4 simulate mode (WS4): eval case runs and editor preview runs set
    # this so the harness swaps the ToolRuntime for the simulated one —
    # side-effecting tools return mocks, every call is recorded, and no real
    # side effect can happen. Carried to nested children (crew-as-node,
    # pipeline-as-tool) so the whole run tree simulates.
    simulate: bool = False

    @property
    def nested(self) -> bool:
        return bool(self.step_prefix)


class StepMock(BaseModel):
    """Step Workbench 1.1: a step's stand-in output, on the one port it names.
    The port is how a test picks an If's branch or a Switch's case; a pin has
    no port and is written as `main` (`true` too for an If)."""

    port: str = "main"
    items: list[dict[str, Any]] = Field(default_factory=list)


class RunOptions(BaseModel):
    """A draft run's options doc (`run_options_key`), written by the studio API
    or the eval gateway before the run starts and read once by
    `load_execution_plan`. It rides the object store rather than `RunInput`
    so the workflow's start payload stays the four §6.2 fields.

    - `start_node_id` + `scope` (1.2): `step` runs that step and the unknown
      upstream feeding it; `from` adds everything downstream; `flow` is the
      whole flow. A doc with only `start_node_id` (every doc written before
      1.2) means `from`.
    - `source_run_id` (1.3): steps outside the plan take that run's recorded
      output, every port intact.
    - `mocks` (1.1, a test case's `fixture.mocks`): the step does not run; this
      is its output, on the named port.
    - `variables`: overlaid on the flow's `$vars` defaults (a fixture's
      variables, or a past run's snapshot before the scope's start).
    - `live` (1.5): side-effecting steps allowed to really run in a test.
    - `overrides` (flow-test-management R2, a test case's `fixture.overrides`):
      `{step: {param: value}}`, each value replacing that step's param for this
      run only. Applied wherever the run loads its definition
      (`apply_step_overrides`), so the plan, every step and `$node()` agree.
    - `rerun` (resume-plan R4): steps that run although a recorded output, a
      pin or a mock could stand in; covered steps after them stay covered.
    - `stop_before` (R4): the run ends cleanly before these steps (`scoped_plan`).
    - `stale` (R6): reused steps that changed, or whose input did, since the
      source run; their rows say so.
    """

    start_node_id: str | None = None
    scope: Literal["flow", "step", "from"] | None = None
    source_run_id: str | None = None
    mocks: dict[str, StepMock] = Field(default_factory=dict)
    variables: dict[str, Any] = Field(default_factory=dict)
    live: list[str] = Field(default_factory=list)
    overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)
    rerun: list[str] = Field(default_factory=list)
    stop_before: list[str] = Field(default_factory=list)
    # R6: steps reused although they or their input changed since the source
    # run, as the server's plan found them; recorded on their rows.
    stale: list[str] = Field(default_factory=list)
    # 1.5 (D8): the editor's test mode. True (Dry run, the default for Test
    # step and Continue from here when a step is side-effecting) guards every
    # side-effecting step not in `live`; False (Send for real, confirmed in the
    # run plan) runs them. An eval case run (`RunInput.simulate`) is always
    # guarded, whatever this says.
    dry_run: bool = False

    @property
    def resolved_scope(self) -> Literal["flow", "step", "from"]:
        if self.start_node_id is None:
            return "flow"
        return self.scope or "from"


class CrewRunInput(RunInput):
    """§6.4: `CrewWorkflow` start payload. `start_turns`/`resume_value` are
    zero/None on the first run and carried across Continue-As-New so the
    fresh workflow history picks the loop up mid-conversation."""

    conversation_id: str
    # SEC-F3 (§6.8): chat/webhook runs with an end-user identity are
    # untrusted-channel — side-effecting tools gate on HiL approval.
    untrusted_channel: bool = False
    # P6.4: the resolved end-user identity for this conversation (None for
    # editor/API runs). Drives per-end-user memory recall (block ⑤) and the
    # post-conversation extraction step.
    end_user_id: str | None = None
    start_turns: int = 0
    resume_value: ResumeValue = None
    # Chat midturn message B2: the `conversation_messages` row `resume_value`
    # came from, so the turn that consumes it can mark it delivered. None for
    # a run no message started (and for workflows started before the column).
    input_message_id: str | None = None
    # Answer delivery R1: "Retry from where it failed". This run re-runs the
    # failed turn that answered this message: `resume_value` carries the
    # message, and the segment adds it only if that turn never did, then
    # resumes the turn's last checkpoint. Unlike `input_message_id`, nothing
    # claims it: the message was delivered to the failed run.
    retry_message_id: str | None = None
    # P14 F1: binary refs (never bytes, §6.2) a tool emitted in earlier
    # segments, carried across Continue-As-New so the run's final crew-node
    # output item keeps every ref, not just the last generation's.
    carried_binary: dict[str, BinaryRef] = Field(default_factory=dict)
    # CE13: a Crew step's own cost cap, which wins over the crew's. None = use
    # the crew's (`CrewSpec.max_cost_usd`). Carried across Continue-As-New by
    # `model_copy`; what the run has spent is read from its ledger, never carried.
    max_cost_usd: float | None = None
    # CE14: a Crew step's own `output_schema`, which wins over the crew's Agent
    # root. Carried across Continue-As-New like the cap.
    output_schema: dict[str, Any] | None = None
    # (`step_mode` was removed 2026-11-09, O16: every crew run steps. An open
    # run's stored input may still carry it; the model ignores extra fields.)

    def next_segment(
        self, turns: int, resume: ResumeValue, binary: dict[str, BinaryRef] | None = None
    ) -> "CrewRunInput":
        """The Continue-As-New payload (§6.4): same run coordinates, the
        turn count so far, any human reply not yet consumed, and the binary
        refs accumulated so far (P14 F1)."""
        return self.model_copy(
            update={
                "start_turns": turns,
                "resume_value": resume,
                "carried_binary": dict(binary or {}),
            }
        )


class AttachmentRef(BaseModel):
    """P8.7 (WS6): a stored upload the chat harness turns into model input.
    Refs-not-payloads (§6.2) — only this small descriptor rides Temporal
    history and the `human_input` signal; the bytes stay in the object store
    under `key`, fetched activity-side by the harness at segment build. The
    content type is validated against the server-side allowlist before a ref
    is ever minted, so the harness trusts it to pick the model-input shape."""

    id: str
    name: str
    content_type: str
    size: int
    key: str


# Chat midturn message (design `02-message-queue-design.md` §3-§4): routing
# offers a message to a live `CrewWorkflow` as this Update, with the message
# id as the update id. The validator accepts only while the crew is parked on
# a person; a crew that is busy or closing rejects with `CONVERSATION_BUSY`,
# and routing queues the message as the next turn instead.
SEND_HUMAN_INPUT_UPDATE = "send_human_input"
CONVERSATION_BUSY = "ConversationBusy"


class HumanMessage(BaseModel):
    """§6.8: one `human_input` signal payload — the inbox entry a parked
    `CrewWorkflow` resumes on. A plain reply carries only `content`; an
    approval verdict sets `decision` (+ `edited_args` for `edit`, with
    `content` doubling as the reject/respond message). P8.7: a chat turn may
    also carry `attachments` (uploads) the harness renders into model input."""

    content: str = ""
    decision: HumanDecision | None = None
    edited_args: dict[str, Any] | None = None
    # P8.7 (WS6): append-only, back-compat — older payloads have no field and
    # deserialize to []. Only the widget message surface sets it today.
    attachments: list[AttachmentRef] = Field(default_factory=list)
    # Phase 4 approval gate: who decided, as the API's audit principal names
    # them. Append-only and unused by the crew path — a pipeline gate stamps it
    # onto the items it passes through, because "approved" without "by whom" is
    # not an audit trail. Never trusted from the signal alone: the route sets it
    # from the authenticated caller, never from the request body.
    decided_by: str = ""

    def resume_payload(self) -> str | dict[str, Any]:
        """What the harness resumes the graph with (§6.8): the reply text
        for `input` interrupts, a decision dict for `approval` gates. P8.7: a
        plain reply that carries attachments becomes a `{message, attachments}`
        dict so the refs survive to the harness (a bare reply stays a string —
        back-compat with every existing chat/HiL path)."""
        if self.decision is None and not self.attachments:
            return self.content
        payload: dict[str, Any] = {}
        if self.decision is not None:
            payload["decision"] = self.decision
        if self.content:
            payload["message"] = self.content
        if self.edited_args is not None:
            payload["args"] = self.edited_args
        if self.attachments:
            payload["attachments"] = [a.model_dump() for a in self.attachments]
        return payload


class CrewSpec(BaseModel):
    """`load_crew` result (§6.5): only the loop-control knobs the workflow
    branches on. Everything the harness needs (instructions, members, tools,
    model profile) stays activity-side — refs-not-payloads (§6.2)."""

    # Bounded: 0 turns would end a crew before it starts (and report success),
    # a 0-turn segment would loop without ever advancing, and a 0 s wait times
    # out on arrival. Each is refused at load as the author's error.
    max_iterations: int = Field(default=40, ge=1)
    segment_max_turns: int = Field(default=10, ge=1)  # §6.4 default
    human_input_timeout_s: float = Field(default=86_400.0, gt=0)  # 24 h park
    timeout_default: str = "No human reply arrived in time; continue with your best judgment."
    # What a run that used every turn without answering does: fail
    # (`workflow.turn_limit`), or succeed with what the lead last said.
    on_max_iterations: Literal["fail", "return_last"] = "fail"
    # What an unanswered *question* does once the wait runs out: hand the lead
    # `timeout_default`, or fail (`workflow.human_timeout`). An approval that
    # times out is rejected either way — never approved (§6.8).
    on_human_timeout: Literal["continue", "fail"] = "continue"
    # P9.2 error workflows: the crew flow's on-failure handler
    # (`FlowDefinition.settings.error_flow_id`), carried so a failed
    # top-level crew run can dispatch it like a pipeline does.
    error_flow_id: str | None = None
    # CE13: the most one run of this crew may spend, lead plus members plus any
    # pipeline it runs as a tool. None = no cap (the workspace budget, P9.7,
    # still applies). Not positive is an authoring error, not "no limit".
    max_cost_usd: float | None = Field(default=None, gt=0)
    # Crew step mode S4b (ADR L3): how many member children one step runs at
    # once. The rest wait in the workflow, not on the queue. Set by
    # `load_crew` from the workspace's MS4 heavy cap.
    max_parallel_members: int = Field(default=4, ge=1)
    # Crew economy C3 (O2): how many steps one delegation may take. None is
    # "the crew's `max_iterations`", which is what a history recorded before
    # C3 holds (no such field), so it replays to the old limit. Set by
    # `load_crew` for every run it loads.
    member_max_turns: int | None = Field(default=None, ge=1)


class UsageTotals(BaseModel):
    """P4.9 run-level rollup as `finalize_run` reads it back (§6.5
    `record_usage`): the SUM over the run's `run_steps` usage columns."""

    tokens_in: int = 0
    tokens_out: int = 0
    total_cost_usd: Decimal = Decimal(0)


class MemberStep(BaseModel):
    """Crew step mode S4b: the segment is one step of a member, run by its
    `CrewMemberWorkflow`. The harness's `_MemberStep`, as the engine sends it."""

    name: str
    call_id: str  # the lead's `task` call: the delegation's id
    brief: str
    # The lead's turn that delegated: the member's events carry it, and with
    # `call_id` it names the delegation (a call id alone can repeat).
    lead_turn: int = 0
    # CE2: the delegation's event cap so far (shown, then held back).
    events_shown: int = 0
    events_hidden: int = 0
    # Crew economy C3: this is the delegation's last allowed step, so the
    # member is asked to answer now from what it has. An argument only: set
    # by `CrewMemberWorkflow` per step, never compared on replay.
    last_step: bool = False


class CrewMemberInput(BaseModel):
    """Crew step mode S4b: a `CrewMemberWorkflow` start payload, one per
    delegation. `run` is the lead's run, with no message to claim."""

    run: CrewRunInput
    member: MemberStep
    thread_id: str
    max_turns: int = Field(ge=1)
    max_cost_usd: float | None = None
    # S4b-3: a member that waited on a person goes on in a new child, from its
    # step count, with the person's reply to resume its thread with.
    start_turns: int = 0
    resume_value: Any = None


class CrewSegmentInput(BaseModel):
    """§6.4: one `run_crew_segment` activity invocation. `thread_id` is the
    conversation id — the harness derives the tenant-scoped thread key
    (`TenantCheckpointer.thread_key`, §10.3) from it plus the workspace."""

    run: CrewRunInput
    thread_id: str
    resume_value: ResumeValue = None
    turn_budget: int
    # P4.9: the workflow's turn count when this segment starts — a
    # deterministic per-segment ordinal that keys the segment's usage step
    # (`crew-usage:{segment_seq}`) so at-least-once retries stay idempotent.
    segment_seq: int = 0
    # OB-T2: whether this segment stores each model call's prompt and
    # response. Resolved from the workspace setting by the activity (never
    # read in a workflow body), so a mid-run toggle cannot leave one run half
    # captured. Off by default — capture is opt-in per workspace (OB-D2).
    capture_prompts: bool = False
    # CE13: the run's cost cap, set by the workflow from `CrewSpec`; the
    # activity reads what the run has spent and hands the harness the rest as
    # `cost_budget_usd`, so a long segment stops at its next superstep.
    max_cost_usd: float | None = None
    cost_budget_usd: float | None = None
    # Answer delivery C1: what the run's earlier segments and attempts have
    # already recorded, read by the activity. The live `usage` event adds it,
    # so the chat footer shows the run's total, not this attempt's alone.
    usage_base: UsageTotals | None = None
    # Crew economy C1: what one model call of this agent may write, for its
    # cost reservation: 1.25x the most it has written in a step of this run,
    # never below the harness's floor. Set by the activity (never the
    # workflow), and only when the step reserves.
    output_allowance: int | None = None
    # Crew step mode S4b: set when the segment is a member's step.
    member: MemberStep | None = None


class RecordSegmentUsageInput(BaseModel):
    """Crew segment resilience A3: a segment's final attempt died (heartbeat
    timeout) with nobody left to ledger its spend, so the workflow hands its
    last heartbeat details — the usage rows that attempt had reached — to
    `record_segment_usage`."""

    segment: CrewSegmentInput
    details: list[Any]


class SegmentResult(BaseModel):
    """§6.4: why the segment returned. `answer` is set for `final_answer`;
    `prompt` carries the question/approval ask for `awaiting_human`, with
    `human_kind` naming the §6.8 payload kind and `pending_tool` the
    gated tool call ({"name", "args"}) for `approval`."""

    kind: SegmentKind
    turns_used: int
    answer: str | None = None
    prompt: str | None = None
    human_kind: HumanKind | None = None
    pending_tool: dict[str, Any] | None = None
    # P4.10c pipeline-as-tool: the harness `run_pipeline` interrupt payload
    # ({"flow_id", "input"}) when kind == "pipeline_call" — the workflow runs
    # the child `PipelineWorkflow` and resumes the segment with its result.
    pipeline_call: dict[str, Any] | None = None
    # CE15: the `code_run` interrupt payload ({"code", "data", "files"}) when
    # kind == "code_run". The workflow runs it on engine-workers, never in the
    # ai-worker that ran this segment, and resumes with the result.
    code_run: dict[str, Any] | None = None
    # Phase H S1: when kind == "tool_calls", the lead paused on several calls
    # in one turn. Each is {"id": interrupt id, "kind": "pipeline_call" |
    # "code_run", plus that kind's payload under the same key as above}. The
    # workflow runs them all and resumes with {interrupt id: result}.
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    # P4.9 kill-switch: set by `run_crew_segment` after the segment's ledger
    # write; the workflow finalizes `cancelled` instead of looping on.
    budget_exceeded: bool = False
    # CE13: the run has spent its cost cap — set by `run_crew_segment` after
    # the segment's usage is ledgered. The workflow fails the run, non-retryably.
    cost_capped: bool = False
    # Chat midturn message B3: the message this turn was started to answer
    # was cancelled, expired, or answered by another turn before it ran — set
    # by the first `run_crew_segment` before the model is called. The workflow
    # cancels the run as `superseded`.
    superseded: bool = False
    # P14 T6: refs (never bytes, §6.2) for binary a tool produced this
    # segment, keyed by tool-call — carried to the crew node's output item.
    binary: dict[str, BinaryRef] = Field(default_factory=dict)
    # knowledge-plugins E2: on `final_answer`, the passages its `[n]` markers
    # cite (already published to the run's stream as a `citations` event).
    citations: list[dict[str, Any]] = Field(default_factory=list)
    # CE14: the object a `final_answer` carried when the crew has an
    # `output_schema`; `answer` then holds the chat's text for it.
    structured: dict[str, Any] | None = None
    # Crew step mode S4b, a member's step only: the CE2 event cap's counts
    # ({"shown", "hidden"}) for its next step; on a final answer, whether it
    # read outside content (CE5), and `answer_ref` in place of `answer` when
    # the reply is too big for history (`{"reply": str}` at that key).
    member_events: dict[str, int] | None = None
    read_untrusted: bool = False
    answer_ref: str | None = None


class SuspensionInfo(BaseModel):
    """§17.13: what a suspended step tells its workflow — what to wait for and
    until when. `deadline` is computed in the activity, so the workflow reads
    it from history and replays it exactly. `attempt` is the node attempt that
    suspended (absolute, across re-dispatches), so a retry after a reported
    failure knows which attempt comes next."""

    kind: Literal["callback", "poll"]
    deadline: datetime
    attempt: int = 1
    # callback: the token the `resume_step` signal names.
    token_id: str | None = None
    # poll: the schedule (`PollWait`), and a provider's `Retry-After` floor on
    # the next interval when a tick came back pending.
    first_after_s: float = 5.0
    max_wait_s: float = 0.0
    retry_after_s: float | None = None


class StepResult(BaseModel):
    """§6.2: the small per-node result through history. `emitted_ports`
    feeds `plan.should_run` branch pruning (§6.3); `step_id` is the node id
    (deterministic, so at-least-once retries write idempotently, §6.5)."""

    step_id: str
    # `suspended` (§17.13): the step handed its work off; `suspension` says what
    # the workflow waits for. Engine-internal, never an SDK contract.
    status: Literal["succeeded", "failed", "suspended"]
    suspension: SuspensionInfo | None = None
    output_ref: str | None = None
    items_count: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    emitted_ports: list[str] = Field(default_factory=list)
    # P4.9 kill-switch: True when this step's ledger write tipped the
    # workspace over an enabled budget — the workflow cancels at the next
    # step boundary instead of dispatching further activities.
    budget_exceeded: bool = False
    # §6.7 `$vars` (D-V4): what this step wrote through `ctx.set_variable`,
    # buffered during `execute()` and lifted here on success only — the
    # workflow merges it into the run's variables. Same shape as the usage
    # buffer it copies: the node records, the activity collects, the workflow
    # consumes. Empty for every node that writes none, which is all but one.
    variable_updates: dict[str, Any] = Field(default_factory=dict)


class RunOutput(BaseModel):
    run_id: str
    status: RunStatus
    failed_node_id: str | None = None
    # The sentence a person reads. Node-level consumers (the on_error matrix's
    # error item, a loop pass's `failed` port, the agent's observation of a
    # `run_pipeline` call) all want prose, so this stays a plain string.
    error: str | None = None
    # T2.2: the same failure, classified — carried alongside so a parent can
    # finalize its own run row with the child's code and ref instead of
    # re-deriving a weaker classification from the sentence.
    run_error: "RunError | None" = None
    # P4.10b: a nested crew's final answer — the parent pipeline persists it
    # as the crew node's "main" output so downstream nodes can read it.
    answer: str | None = None
    # P14 T6: refs (never bytes, §6.2) for binary a tool produced — persisted
    # onto the crew node's output item alongside `answer`.
    binary: dict[str, BinaryRef] = Field(default_factory=dict)
    # CE14: a nested crew's structured answer, which becomes the crew node's
    # output item in place of `{"answer": …}`.
    structured: dict[str, Any] | None = None


class NodeStepInput(BaseModel):
    run: RunInput
    node_id: str
    # §6.7 `$vars`: the run's variables as of this dispatch. Travelling in the
    # *input* is what makes a retry idempotent (D-V5) — a second attempt of
    # `{{ $vars['n'] + 1 }}` resolves against the same snapshot as the first.
    variables: dict[str, Any] = Field(default_factory=dict)
    # §17.13 (D-CF11): attempts already spent before this dispatch. A node's
    # retry budget is normally the activity retry policy, so Temporal's own
    # attempt counter is the node attempt; when a suspended step's resume or
    # poll reports a failure, the *workflow* re-dispatches the step, Temporal's
    # counter restarts at 1, and this carries the difference.
    attempt_base: int = 0


class StepTestInput(BaseModel):
    """Step Workbench 1.6 (D11): one ephemeral Test step. `run` is a draft-
    shaped RunInput whose `run_id` is the test's own id: the definition, the
    options doc and the known upstream outputs are staged under it by the API,
    so the step loads exactly as a run's step would. `inputs_ref` (inline
    inputs, the previous step's attempt) replaces input loading when set."""

    run: RunInput
    node_id: str
    inputs_ref: str | None = None
    item_index: int | None = None
    variables: dict[str, Any] = Field(default_factory=dict)


class StepTestResult(BaseModel):
    """What the step record of a Test step would have said, returned instead
    of written. `needs_run`: the step suspends, so it needs a real run."""

    node_id: str
    status: Literal["succeeded", "failed", "needs_run"]
    output_ref: str | None = None
    emitted_ports: list[str] = Field(default_factory=list)
    ports: dict[str, int] = Field(default_factory=dict)
    items_in: int | None = None
    logs: list[str] | None = None
    sent: dict[str, Any] | None = None
    duration_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: Decimal | None = None
    cost_source: str | None = None
    provider: str = ""
    model: str = ""
    variables_after: dict[str, Any] | None = None
    error: str | None = None
    error_field: str | None = None


class StepTestRun(BaseModel):
    """`StepTestWorkflow` input: the steps to run in order (unknown upstream
    first, the tested step last) under one test id."""

    run: RunInput
    steps: list[str]
    inputs_ref: str | None = None
    item_index: int | None = None
    variables: dict[str, Any] = Field(default_factory=dict)


class StepTestOutcome(BaseModel):
    results: list[StepTestResult] = Field(default_factory=list)


class ResumeStepInput(BaseModel):
    """§17.13: `finish_node` / `poll_node` — the second half of a suspended
    step, run against the same inputs and variables it was dispatched with.
    `attempt` is the one that suspended, so the step row and the ledger see one
    attempt, not two."""

    run: RunInput
    node_id: str
    variables: dict[str, Any] = Field(default_factory=dict)
    attempt: int = 1
    kind: Literal["callback", "poll"]
    token_id: str | None = None
    event_ref: str | None = None
    # poll: the moment the step's wait ends, for the timeout sentence.
    deadline: datetime | None = None


class PrepareWaitInput(BaseModel):
    """§17.13 `prepare_wait_resume`: mint (or find) a webhook Wait's token and
    open its step. `variables` rides along for the step row's snapshot."""

    run: RunInput
    node_id: str
    variables: dict[str, Any] = Field(default_factory=dict)


class ResumeSignal(BaseModel):
    """§17.13 `resume_step`: the resume route stored a callback body at
    `event_ref` and spent `token_id`. Idempotent by `token_id` (review R6)."""

    token_id: str
    event_ref: str


class WaitingStepInput(BaseModel):
    """§17.13 housekeeping for a suspended step that will not resume: its wait
    ran out (`reason="timeout"`, which fails the step) or its run was cancelled
    (`"cancelled"`, which only revokes the token)."""

    run: RunInput
    node_id: str
    # `released`: a Wait whose `on_timeout` is `continue` — the token is
    # revoked and the step succeeds, passing its input items through.
    reason: Literal["timeout", "cancelled", "released"]
    kind: Literal["callback", "poll"]
    token_id: str | None = None
    wait_s: float = 0.0
    variables: dict[str, Any] = Field(default_factory=dict)
    attempt: int = 1


class AsyncGuardrailInput(BaseModel):
    """§6.5 `run_async_guardrails` payload (WS4 async tier, P7.1): the
    response to judge arrives as either the crew's final answer (`text`) or
    an agent step's `output_ref` (refs-not-payloads); `chunk_ids` seeds the
    groundedness context on top of any ids found in the output document."""

    run: RunInput
    step_id: str | None = None
    output_ref: str | None = None
    text: str | None = None
    chunk_ids: list[str] = Field(default_factory=list)
    #: knowledge-plugins G3: the answer's citations (`n`, `chunk_id`, `text`),
    #: so groundedness can check each cited claim against what it cites.
    citations: list[dict[str, Any]] = Field(default_factory=list)


class PersistErrorOutputInput(BaseModel):
    """continue/error_output routing (§6.6): the failed node's error item is
    persisted by an activity so downstream input loading stays uniform —
    every input is a ref, including synthesized error items."""

    run: RunInput
    node_id: str
    port: Literal["main", "error"]
    code: str
    message: str
    # C1: the failed step's findings, already capped, read off the activity
    # failure by the workflow. `None` for crew/sub-flow/loop failures and for
    # a step that reported none.
    findings: list[dict[str, Any]] | None = None


class PersistCrewNodeOutputInput(BaseModel):
    """P4.10b: after a crew-as-node child completes, the parent pipeline
    persists the crew's final answer as the node's "main" output doc — the
    same shape any node's output takes, so downstream input loading and
    `$node()` reads stay uniform."""

    run: RunInput
    node_id: str
    answer: str
    # P14 T6: refs (never bytes, §6.2) for binary the crew's tools produced —
    # written onto the node's "main" output item so a downstream Save Asset
    # persists them.
    binary: dict[str, BinaryRef] = Field(default_factory=dict)
    # CE14: the crew's structured answer; when set it *is* the item's json.
    structured: dict[str, Any] | None = None


class StageCrewInput(BaseModel):
    """Stage one crew-as-node step's input (P4.10b). The crew node used to
    hand over control but no data: `CrewRunInput` carries run coordinates
    only, so the crew opened on an empty conversation and had to guess at
    (or ask a human for) what the pipeline had already computed upstream.

    This is `StageSubflowInput`'s counterpart for the crew branch — it writes
    the node's `main` items as the child's trigger doc under the node's step
    prefix, which `_initial_message` reads to open the conversation. There is
    no `input_schema` contract to enforce: a crew has no Sub-workflow Trigger
    to declare one, so the items go over as-is."""

    run: RunInput
    node_id: str


class CrewStage(BaseModel):
    """What `stage_crew_input` hands back to the workflow (SEC5). Before SEC5
    the activity returned nothing, so a replayed pre-SEC5 history yields None
    here; the workflow reads this only under its patch marker."""

    untrusted_channel: bool = True


class RunOrigin(BaseModel):
    """What started a run, as the run row records it (SEC5)."""

    trigger_type: str | None = None
    end_user_id: str | None = None


# SEC5 (security sweep S2): the triggers whose input an operator or a workspace
# member chose. Everything else (a webhook, a polled inbox or feed, a digest of
# trigger events, a chat, an error run carrying another run's data, and any
# type added later) is someone else's text. An allow-list, so a new trigger
# type is untrusted until someone says otherwise here.
TRUSTED_TRIGGER_TYPES: frozenset[str] = frozenset({"schedule", "eval", "api"})


def untrusted_trigger(origin: RunOrigin | None) -> bool:
    """True when the run came in on an external channel, so its agents gate
    side-effecting tools on approval (`CrewRunInput.untrusted_channel`). An
    `api` run made for an end user (`/v1` with an end-user id) is external too.
    Unknown fails closed."""
    if origin is None or origin.trigger_type not in TRUSTED_TRIGGER_TYPES:
        return True
    return origin.end_user_id is not None


class StageSubflowInput(BaseModel):
    """P9.2: validate + stage one Execute Sub-workflow step. The activity
    assembles the node's input items, checks them against the child trigger's
    `input_schema` contract, and writes them as the child's trigger doc under
    the node's step prefix. The child coordinates were pinned into the
    `PlanNode` by `load_execution_plan`."""

    run: RunInput
    node_id: str
    flow_id: str
    flow_version: int


class SubflowStage(BaseModel):
    """`stage_subflow_input` outcome: `error` names the contract violation
    (wrong flow type, no Sub-workflow Trigger, schema mismatch) — the node
    fails through its on_error matrix without ever starting the child."""

    error: str | None = None


class PersistSubflowNodeOutputInput(BaseModel):
    """P9.2: after a sub-workflow child completes, the parent persists the
    child's last emitted "main" output as this node's output doc — the same
    shape any node emits, so downstream input loading and `$node()` reads
    stay uniform."""

    run: RunInput
    node_id: str
    flow_id: str
    flow_version: int


class StageLoopIterationInput(BaseModel):
    """§WS2 Loop: stage pass `iteration` of a loop node. `for_each` slices the
    node's own input items into the pass's batch; `while` carries the previous
    pass's collected output forward as this pass's input. Either way the items
    are checked against the body trigger's `input_schema` and written as the
    child's trigger doc under the pass's `{node}:{k}.` prefix."""

    run: RunInput
    node_id: str
    flow_id: str
    flow_version: int
    iteration: int
    mode: str
    batch_size: int


class LoopStage(BaseModel):
    """`stage_loop_iteration` outcome. `error` names a refusal, so the node
    fails through its on_error matrix without starting the child; `exhausted`
    means `for_each` ran out of input items — the loop stops cleanly, which is
    not a failure.

    `contract_violation` separates the two kinds of `error`. A batch that does
    not match the body trigger's `input_schema` is *bad data*, and an author who
    chose `on_item_error: skip` asked for bad data to bounce to the `failed`
    port rather than end the run — one malformed row must not cost the other
    nine hundred and ninety-nine. Everything else (no Sub-workflow Trigger, the
    body is a crew) is an authoring defect that no per-item policy should
    swallow, so it stays fatal.

    `total_items` is reported on pass 0 of a `for_each` only, and is what makes
    the truncation refusal possible: the count is known before any pass runs,
    so a list too long for `max_iterations` fails with nothing half-done
    instead of processing a prefix of itself and reporting success."""

    error: str | None = None
    exhausted: bool = False
    contract_violation: bool = False
    total_items: int | None = None


class CollectLoopIterationInput(BaseModel):
    """§WS2 Loop: after pass `iteration`'s child completes, persist its result
    under the pseudo-node id `{node}:{k}` — the same "last node in stored order
    with a main output" rule sub-workflows use. No StepRecord is written for
    the loop node here; `finalize_loop_output` writes the one record that
    stands for the whole loop."""

    run: RunInput
    node_id: str
    flow_id: str
    flow_version: int
    iteration: int


class LoopCollected(BaseModel):
    """What a collected pass produced, for the workflow's history.

    `status`/`message` are the body's own account of itself, read off a
    `tamtree.return` step's `_return` envelope when the body ran one. Absent
    means the body never said, and the pass is `succeeded` because it did not
    crash — the only thing the engine can honestly infer on its own."""

    items_count: int = 0
    output_ref: str = ""
    status: str | None = None
    message: str | None = None


class EvaluateLoopConditionInput(BaseModel):
    """§WS2 Loop, D-L4: resolve a `while` loop's condition in an activity —
    workflow code has no evaluator. The scope is the pass's output (`$json` =
    its first item) plus the run's variable snapshot (`$vars`), which the
    workflow passes in because it is the only holder of the live dict."""

    run: RunInput
    node_id: str
    iteration: int
    condition: str
    variables: dict[str, Any] = Field(default_factory=dict)


class LoopFailure(BaseModel):
    """One `for_each` pass that failed under `on_item_error: skip`."""

    iteration: int
    error: str


class LoopPassRecord(BaseModel):
    """One pass of a loop, whatever became of it — the `status` port's source.

    Every pass produces exactly one of these, which is the whole point: `main`
    concatenates the passes' *items*, so a pass that emitted none disappears
    from it entirely, and `failed` only ever holds the ones that broke. Neither
    port can answer "what happened to item 37", and a downstream `Merge` cannot
    zip them back together because it only appends.

    `status` is `succeeded` or `failed` by default; a body that ran a
    `tamtree.return` step may name its own outcome (`skipped`, or anything an
    author finds useful), which is what lets "correctly did nothing" read
    differently from "did the work"."""

    iteration: int
    status: str
    error: str | None = None
    message: str | None = None
    duration_ms: int = 0


class FinalizeLoopOutputInput(BaseModel):
    """§WS2 Loop: assemble the loop node's own output doc from the passes that
    ran and record its single step. `for_each` concatenates every pass's items
    in order; `while` takes the last pass only (the loop is a fold). Each entry
    in `failures` becomes one item on the `failed` port."""

    run: RunInput
    node_id: str
    mode: str
    iterations: int
    failures: list[LoopFailure] = Field(default_factory=list)
    # Additive with a default, and `failures` stays: an activity input that
    # gains an optional field still replays against histories written before it
    # existed, whereas removing or renaming one does not.
    passes: list[LoopPassRecord] = Field(default_factory=list)


class ClaimedReply(BaseModel):
    """Chat midturn message B3: a message that was waiting in the
    conversation's queue when its crew parked on a question, taken as the
    reply — what a mid-turn message did before there was a queue."""

    message_id: str
    message: HumanMessage


class TakeTurnInputInput(BaseModel):
    """O9 (design §4.1): a turn started by Update-with-Start whose Update
    never landed reads its message from Postgres, the source of truth."""

    run: CrewRunInput


class ParkCrewForHumanInput(BaseModel):
    """P4.10b: make a crew's `request_human_input` wait legible and
    answerable when that crew is running as a pipeline node.

    `CrewWorkflow` parked on `wait_condition` and left everything else alone:
    the run row stayed `running`, no step row was written for the crew node,
    and the only `awaiting_human` event came from the harness with an empty
    payload. So the run read as "Running" with the crew node absent from the
    tree, and `POST /runs/{id}/human` — which requires `awaiting_human` and
    signals `run-{run_id}` — could neither pass its status check nor reach the
    child execution.

    `workflow_id` is this crew execution's own id (`run-{run_id}-{prefix}`),
    which is what a reply must be signalled to; `node_id` is the crew node in
    the parent pipeline, derived from the step prefix."""

    run: CrewRunInput
    workflow_id: str
    kind: HumanKind
    prompt: str
    pending_tool: dict[str, Any] | None = None


class ResumeCrewFromHumanInput(BaseModel):
    """P4.10b: the reply (or the timeout default) landed — put the shared run
    row back to `running` and close the crew node's step row."""

    run: CrewRunInput
    timed_out: bool = False
    # Chat midturn message B3: the `conversation_messages` row the reply came
    # from (the `send_human_input` update id), marked delivered to this run.
    # None for a signalled reply or a timeout.
    message_id: str | None = None


class ParkForApprovalInput(BaseModel):
    """Phase 4 approval gate: park the run at `node_id` and tell anyone
    watching. The activity transitions the run to `awaiting_human` through the
    §6.2 validator, writes the node's `running` step row, and publishes the
    §17.4 `awaiting_human` event carrying the resolved headline and context —
    resolved *here*, because an activity has the evaluator and the step's input
    items and workflow code has neither.

    `workflow_id` rides along so the event names the execution a decision must
    be signalled to; `variables` is the run's `$vars` snapshot, the same one
    every other step's expressions resolve against."""

    run: RunInput
    node_id: str
    workflow_id: str = ""
    variables: dict[str, Any] = Field(default_factory=dict)


class ApprovalPark(BaseModel):
    """What the park recorded, for the workflow's history and for the resume
    step record — the reviewer sees the resolved strings, so the resume must
    write back the same ones the park published."""

    title: str = ""
    message: str = ""


class ResumeFromApprovalInput(BaseModel):
    """Phase 4 approval gate: the decision came in (or the wait timed out) —
    transition the run back to `running`, persist the node's output document on
    the decided port, and record the completed step.

    The items pass through unchanged apart from `_approval` on each one (the
    same underscore convention `_check` uses), so a downstream step reads the
    data it would have read without the gate and can still see who cleared it."""

    run: RunInput
    node_id: str
    decision: str  # "approve" | "reject"
    message: str = ""
    decided_by: str = ""
    title: str = ""
    timed_out: bool = False


class ErrorRunInput(BaseModel):
    """P9.2 error workflows: create the error-handler run for a failed
    top-level run. The store guards unpublished/non-pipeline handlers and
    refuses cascades (a run that was itself started by an error workflow
    never dispatches another one); the activity stages the error payload as
    the new run's trigger items."""

    run: RunInput
    error_flow_id: str
    failed_node_id: str | None = None
    message: str = ""


class ErrorReport(BaseModel):
    """D-E7: the operator's view of one boundary capture — everything the
    tenant-facing `RunError` deliberately does not carry.

    Written once per *attempt* (not just the final one), so a transient that
    flapped and eventually succeeded stays visible in triage. `ref` is both the
    primary key and the support handle: what a customer pastes into a ticket
    and what `tamtree errors show` resolves. Tracebacks can contain tenant data
    (the motivating incident's traceback included the SQL parameters), so these
    rows are operator-only and swept on a retention window (§10.4).
    """

    ref: str  # "ERR-…" — PK, and the handle on the tenant's banner
    code: str
    category: str
    workspace_id: str | None = None
    run_id: str | None = None
    activity: str | None = None
    attempt: int = 1
    exception_class: str
    message: str  # the *raw* exception text — never shown to a tenant
    traceback: str
    context: dict[str, Any] = Field(default_factory=dict)


class PreparePipelineCallInput(BaseModel):
    """P4.10c: resolve + stage one `run_pipeline` tool call. `ordinal` is the
    crew workflow's turn count at the call — deterministic and strictly
    increasing, so it keys the child's step prefix and workflow id."""

    run: CrewRunInput
    # An int for a lone call; "<turns>-<n>" for the n-th call of a
    # `tool_calls` segment (S1), which share one turn count.
    ordinal: int | str
    flow_id: str
    input: dict[str, Any] | str | None = None


class PipelineCallPlan(BaseModel):
    """What `prepare_pipeline_call` hands back: the pinned child coordinates
    plus the composed step prefix the child's writes are namespaced under.
    `error` is set (and the child is not run) when the referenced flow has no
    published version — the crew resumes the segment with the error so the
    lead agent can react instead of failing the whole run."""

    flow_id: str
    flow_version: int = 0
    task_queue: str = ""
    step_prefix: str = ""
    error: str | None = None


class CollectPipelineCallInput(BaseModel):
    run: CrewRunInput
    call: PipelineCallPlan


class PipelineCallResult(BaseModel):
    """What the segment resumes with: the "main" item payloads of the last
    child node that emitted output (`output_ref` names the doc). A pipeline
    result is a small structured value, so it rides history directly — the
    lead agent's `run_pipeline` tool returns it to the model."""

    output_ref: str | None = None
    output: list[dict[str, Any]] = Field(default_factory=list)


class RunCodeToolInput(BaseModel):
    """CE15: one `code_run` call, run by `CrewActivities.run_code_tool` on
    `tq-default`. `ordinal` is the workflow's own count of calls, so it keys
    the call's step row deterministically. `data` is capped by the harness
    (it rides workflow history); scratch files are read from the object
    store by the activity, never passed through here."""

    run: CrewRunInput
    ordinal: str
    code: str
    data: Any = None
    files: list[str] = Field(default_factory=list)
    # Crew economy B1: a member's call stages from and writes to its own
    # scratch doc (`crew_member_fs_key`); unset, the lead's.
    member_lead_turn: int | None = None
    member_call_id: str | None = None


class RunToolInput(BaseModel):
    """Crew step mode S3: one parked tool call, run by `CrewActivities.run_tool`
    on `tq-tool`. Everything comes from the harness's `tool` interrupt: the
    spec and limits as JSON, and the §17.6 idempotency key minted at the call's
    own turn, so every attempt of the activity sends the same key."""

    run: CrewRunInput
    call_id: str
    spec: dict[str, Any]
    input: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str
    limits: dict[str, Any] = Field(default_factory=dict)


class PublishedFlow(BaseModel):
    """`FlowProvider.resolve_published` result (P4.10): the currently
    published version and the queue the flow routes to (§6.11)."""

    version: int
    task_queue: str


#: Engine API E3: the two run edges an app is told about.
CallbackEvent = Literal["run.completed", "run.awaiting_human"]


class EmitOutputInput(BaseModel):
    run: RunInput
    output_ref: str | None
    idempotency_key: str
    #: Engine API E3: which edge fired. Defaulted, so a history written before
    #: callbacks existed still decodes.
    event: CallbackEvent = "run.completed"


class DeliveryRequest(BaseModel):
    """What `emit_output` hands an `OutputDeliverer` as its `payload` (engine
    API E1). The Protocol's signature is unchanged; this is the shape its
    `payload: Any` carries. The engine sends coordinates, not a body: the
    deliverer reads the run itself, so what it sends is what `/v1` would show
    at that moment."""

    event: CallbackEvent
    workspace_id: str
    flow_id: str


class FinalizeRunInput(BaseModel):
    """Terminal bookkeeping payload (§6.2).

    `error` is the classified `RunError`, not a bare sentence: it is what
    lands in `runs.error` and rides the `run_failed` event, so the workspace
    can say *whose* fault a failure was and an operator can resolve its ref.
    `cancel_reason` stays a plain string — a cancel is not a classified fault
    (`"budget_exceeded"` is the only value today).
    """

    run: RunInput
    status: RunStatus
    failed_node_id: str | None = None
    error: RunError | None = None
    cancel_reason: str | None = None
    # Chat run grouping A7: a crew turn's final answer (or its CE14 structured
    # object), persisted as the run's own output so the turn can be read back
    # once its stream has expired. Only a top-level crew sets them — a nested
    # crew's answer is its parent node's output instead. Append-only: absent
    # on older histories, which then finalize exactly as they always did.
    answer: str | None = None
    structured: dict[str, Any] | None = None
    # Knowledge indexing 5.7: the passages the answer's `[n]` markers cite,
    # kept beside it so a turn read back later still has its sources.
    # Append-only, like `answer`.
    citations: list[dict[str, Any]] | None = None

    @property
    def message(self) -> str | None:
        """The sentence to show, whichever kind of ending this is."""
        if self.error is not None:
            return self.error.message
        return self.cancel_reason


class FinalizeConversationInput(BaseModel):
    """§6.9: clear `conversations.current_workflow_id` at workflow end —
    only when it still points at this workflow (a racing message may have
    already started a successor whose pointer must survive)."""

    workspace_id: str
    conversation_id: str
    workflow_id: str


class ExtractUserMemoryInput(BaseModel):
    """P6.4: post-conversation per-end-user memory extraction. Fired from
    `CrewWorkflow._finish` after finalize, only for a top-level chat run that
    resolved an `end_user_id`. The activity is best-effort — it never fails
    the run (which is already terminal by the time this runs)."""

    workspace_id: str
    conversation_id: str
    end_user_id: str
    run_id: str
    # P6.5: the run's flow coordinates, so the runner can resolve the crew
    # config and apply the authoritative `memory_mode` gate (resolution lives
    # harness-side, never duplicated in the engine).
    flow_id: str
    flow_version: int


class StepRecord(BaseModel):
    """One `run_steps` write (§6.2). Keyed by (run_id, node_id) so
    at-least-once retries upsert the same row instead of duplicating it.

    P4.9: token/cost fields feed the `usage_ledger` — the store writes the
    ledger row in the same transaction as the step upsert, exactly once per
    (run_id, node_id, attempt). `cost_usd` is Decimal (activity-side only, never
    through workflow history) so numeric(18,10) round-trips without drift."""

    run_id: str
    workspace_id: str
    node_id: str
    node_type: str
    step_index: int
    # Decision 5: which try this is, from Temporal's own `activity.info()`.
    # A node retry *is* an activity retry, so the counter is already the thing
    # being counted. It is what lets the ledger's dedupe guard tell a
    # redelivered attempt (collapse onto the row it already wrote) from a
    # genuine second run of the node (new spend, new row) — those were
    # indistinguishable while the key was `(run_id, node_id)` alone, and every
    # attempt after the first was dropped. `1` for every caller outside an
    # activity, which is every non-step ledger writer and every test fake.
    attempt: int = 1
    status: Literal["running", "succeeded", "failed", "skipped"]
    output_ref: str | None = None
    duration_ms: int | None = None
    error: dict[str, str] | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    # T8: `None`, not `Decimal(0)`. A step whose model has no price anywhere on
    # the ladder is *unpriced*, and a zero cannot be told from a free call once
    # it is inside a SUM — which is the bug this whole subproject is about.
    cost_usd: Decimal | None = None
    # Which rung of `tamtree_kernel.pricing.resolve_cost` produced `cost_usd`:
    # billed | listed | free | catalog | unpriced. `None` means no model spend
    # was recorded on this write (the opening `running` upsert, a non-AI step).
    cost_source: str | None = None
    provider: str = ""
    model: str = ""
    # S2: how many items the step received and emitted, and the per-port
    # breakdown of the latter. `None` means "never measured" — the opening
    # `running` upsert has no counts yet, and a row written before this shipped
    # has none at all — so the run tree renders `—` rather than claiming a step
    # emitted nothing. `record_step` leaves a column untouched when its value is
    # `None`, which is what stops the terminal write from clearing an earlier
    # one and what keeps every pre-S2 caller's behaviour identical.
    items_in: int | None = None
    items_out: int | None = None
    ports: dict[str, int] | None = None
    # §WS2 Loop: which pass of an enclosing loop this row belongs to. The column
    # has existed since 0002 and was never written. The pass is also encoded in
    # `node_id`'s prefix (`batch:3.send`), but grouping iterations should not
    # require parsing an id.
    iteration: int | None = None
    # §6.7 `$vars`: the run's variables as of the end of this step, as a full
    # snapshot. Same `None`-means-never-captured rule as `items_in` above, and
    # the same COALESCE treatment in `record_step`, so the opening `running`
    # upsert does not have to know them and the terminal write cannot clear
    # what an earlier one stored.
    #
    # Capped by `capped_variables` before it gets here (D4). What is stored is
    # for *watching* a run; a payload that needs to survive intact has the
    # object store, and the live run is unaffected either way.
    variables: dict[str, Any] | None = None
    # D16 (F): what the step's code printed, as captured lines. Same
    # `None`-means-never-captured rule as everything above it: a row from before
    # this shipped, the opening `running` upsert, and every step whose node runs
    # no authored code all leave it `None`, and `[]` is a measured "it printed
    # nothing". The run view says those two differently.
    #
    # Capped by `capped_logs` before it gets here, for the reason the variables
    # cap exists: this is written per step, so an untrimmed dump is that dump on
    # every step of every run.
    logs: list[str] | None = None
    # Step Workbench 1.4: what the step sent, or in a dry run would have sent
    # (`ctx.report_sent`), already redacted by `redact_sent`. On the step row,
    # never in the output, so downstream data is unchanged. `None` for a step
    # that reported nothing; COALESCEd like `logs`.
    sent: dict[str, Any] | None = None
    # 2.8.0 (function-error-reporting B2): what the step found about its input,
    # as `EnvelopeFinding`-shaped dicts. Same three-way rule as `logs`: `None`
    # is never reported, `[]` a step that checked and found nothing. Capped by
    # `capped_findings` before it gets here.
    findings: list[dict[str, Any]] | None = None
    # run-detail-usefulness W2: a few fields of the first item the step
    # produced, for the run tree's one-line "what came out". Capped by
    # `capped_output_preview`. `None` on the opening `running` write and for a
    # step that produced nothing; COALESCEd like `logs`.
    output_preview: dict[str, Any] | None = None
    # `pinned`: the step replayed pinned data and never executed, so its zero
    # cost is "not re-run", not "free". Written on insert only — a step's origin
    # is fixed by the write that creates its row.
    origin: Literal["executed", "pinned"] = "executed"
    # resume-plan R6: what a precompleted row stood in with (`recorded` from
    # `source_run_id`, a test `case`'s mock, or a pin), and whether it was
    # reused although the step or its input had changed since. Insert-only,
    # like `origin`.
    source: Literal["recorded", "case", "pinned"] | None = None
    source_run_id: str | None = None
    stale: bool = False


ResumePurpose = Literal["node_callback", "wait_webhook", "test_capture"]
ResumeTokenStatus = Literal["prepared", "suspended", "spent", "revoked", "expired"]


class ResumeTokenRequest(BaseModel):
    """§17.13 step suspension: one `resume_tokens` row to mint (cloud-functions
    F2). `workflow_id` is the signal target and is fixed *here*, at prepare: a
    step inside a loop or sub-flow runs in a child workflow
    (`run-{run_id}-{prefix}`), and a callback that beats the activity's return
    must still reach the workflow that will wait for it (review R5)."""

    workspace_id: str
    run_id: str
    workflow_id: str
    node_id: str
    step_prefix: str = ""
    attempt: int = 1
    purpose: ResumePurpose
    expires_at: datetime
    # The connection whose signing secret a callback is verified against
    # (§5.6 step 4). None ⇒ signatures are checked only when present.
    connection_id: str | None = None


class ResumeTokenRecord(BaseModel):
    """A `resume_tokens` row as the engine reads it back — never the token
    itself, which only its hash can find."""

    token_id: str
    workspace_id: str
    run_id: str
    workflow_id: str
    node_id: str
    step_prefix: str = ""
    attempt: int = 1
    purpose: ResumePurpose
    status: ResumeTokenStatus
    state: dict[str, Any] | None = None
    expires_at: datetime
    connection_id: str | None = None
    # Object-store key of the callback body, set when the route spends it.
    event_ref: str | None = None


class ResumeTokenSweepInput(BaseModel):
    """`ResumeTokenSweepWorkflow` argument (tamtree-system, cloud-functions F2):
    one hourly pass over `resume_tokens`, doing two unrelated chores that share
    a table.

    - **The backstop** (§5.2 step 4): a `prepared` token older than
      `prepared_ttl_s` belongs to an activity that died between minting it and
      returning, so nothing will ever wait on it. It is revoked, because until
      then its URL is a live bearer capability for a step nobody is running.
    - **Retention** (§5.4): rows `retention_days` past `expires_at` are
      deleted, with the callback bodies they point at.

    `max_per_workspace` bounds each chore per workspace per tick, so a backlog
    drains over several ticks; both cutoffs are absolute, so every tick is
    idempotent."""

    prepared_ttl_s: int = 3600
    retention_days: int = 30
    max_per_workspace: int = 10_000


class ResumeTokenSweepResult(BaseModel):
    """What one resume-token sweep did."""

    revoked: int = 0
    deleted: int = 0
    bodies_deleted: int = 0


class PlanNode(BaseModel):
    """One node as the workflow sees it (§6.3): role + error policy only.
    Params, manifests, and items stay on the activity side."""

    id: str
    type: str
    role: NodeRole = "standard"
    wait_seconds: float = 0.0
    # §6.6's second Wait shape: an ISO-8601 moment, already normalised to UTC by
    # the activity. Set only in `until` mode, and it wins over `wait_seconds`.
    wait_until: str = ""
    # §17.13 the third Wait shape, "until a webhook is called": the step waits
    # for a POST to its resume URL, up to `wait_max_s`, then fails or passes its
    # items through (`wait_on_timeout`). Defaults describe every older plan, so
    # a replayed history reads a duration/until Wait exactly as before.
    wait_webhook: bool = False
    wait_max_s: float = 0.0
    wait_on_timeout: Literal["fail", "continue"] = "fail"
    timeout_s: int | None = None
    retry_on_fail: bool = False
    max_retries: int = 3
    on_error: OnError = "stop"
    # P4.10b crew-as-node: the referenced crew flow, pinned to its published
    # version (and its §6.11 queue) by `load_execution_plan` — the workflow
    # starts the child `CrewWorkflow` from these without further I/O.
    crew_flow_id: str | None = None
    crew_flow_version: int | None = None
    crew_task_queue: str | None = None
    # CE13: the Crew step's own cost cap (its `max_cost_usd` param), handed to
    # the child as `CrewRunInput.max_cost_usd`.
    crew_max_cost_usd: float | None = None
    # CE14: the Crew step's own `output_schema` (validated at plan time),
    # handed to the child as `CrewRunInput.output_schema`.
    crew_output_schema: dict[str, Any] | None = None
    # P9.2 Execute Sub-workflow: the referenced pipeline flow, pinned the
    # same way — the workflow stages the input contract and starts the child
    # `PipelineWorkflow` from these.
    subflow_flow_id: str | None = None
    subflow_flow_version: int | None = None
    subflow_task_queue: str | None = None
    # §WS2 Loop: the body flow, pinned exactly as the sub-workflow group is —
    # the loop branch starts one child `PipelineWorkflow` per pass from these.
    # The knobs travel with the plan because the workflow decides how many
    # passes to run, and it may not read params (they are activity-side).
    loop_flow_id: str | None = None
    loop_flow_version: int | None = None
    loop_task_queue: str | None = None
    loop_mode: str = "for_each"
    # The raw `{{ }}` string, resolved per pass in an activity (D-L4): workflow
    # code cannot evaluate expressions, and a condition that could not read the
    # pass's output would be useless.
    loop_condition: str = ""
    loop_batch_size: int = 1
    loop_max_iterations: int = 25  # clamped 1..500 by `load_execution_plan`
    loop_on_max_iterations: str = "fail"
    loop_on_item_error: str = "stop"
    # Phase 4 approval gate: only the two knobs the *workflow* acts on. The
    # headline and the reviewer's context stay activity-side, where they can
    # resolve their `{{ }}` expressions against the step's input — the workflow
    # never reads them, so carrying them here would only freeze them unresolved.
    approval_timeout_s: float = 86400.0  # 0 ⇒ wait forever
    approval_on_timeout: str = "reject"


class PlanEdge(BaseModel):
    from_node: str
    from_port: str
    to_node: str
    to_port: str


class WorkflowPlan(BaseModel):
    """The §6.3 execution plan through history: the stored order plus the
    data edges branch pruning needs. Methods are pure functions of the model
    — deterministic, safe in workflow code."""

    task_queue: str
    nodes: list[PlanNode]  # already in stored execution order
    edges: list[PlanEdge]  # data edges (main/error ports) only
    # Pinned upstream outputs injected as pre-completed StepResults (P3.4):
    # their output docs are persisted by `load_execution_plan`, the workflow
    # seeds `results` from them, and the nodes themselves never execute.
    precompleted: list[StepResult] = Field(default_factory=list)
    # P9.2 error workflows: the flow-level on-failure handler
    # (`FlowDefinition.settings.error_flow_id`) — a failed top-level run
    # dispatches one run of this flow with the error payload.
    error_flow_id: str | None = None
    # DP-C/C7: TAMTREE_ENV=dev, stamped by `load_execution_plan` from
    # `EngineSettings.dev_mode` (an activity reads it; the workflow only reads
    # this field, so scheduling stays deterministic). Append-only, default False:
    # replayed histories without it take the prod path unchanged.
    dev_mode: bool = False
    # §6.7 `$vars`: the flow's declared variables as name -> default, so the
    # workflow seeds the run's state without a second load. A dict, not the
    # specs: the workflow only ever needs the starting values.
    variable_defaults: dict[str, Any] = Field(default_factory=dict)
    # Engine API E1: this flow has a callback configured, read once at plan
    # load, so a run that nobody is listening to starts no delivery workflow.
    # A callback therefore applies to runs started after it was set. Default
    # False: a replayed history without it never delivers.
    callbacks: bool = False

    def should_run(self, node_id: str, results: Mapping[str, StepResult]) -> bool:
        """A node runs when any incoming data edge's source emitted items on
        the connected port; sources with no incoming data edges always run."""
        incoming = [edge for edge in self.edges if edge.to_node == node_id]
        if not incoming:
            return True
        return any(
            (result := results.get(edge.from_node)) is not None
            and edge.from_port in result.emitted_ports
            for edge in incoming
        )

    def node(self, node_id: str) -> PlanNode:
        return next(node for node in self.nodes if node.id == node_id)


# -- P6.1 knowledge ingestion (tamtree-system) ---------------------------------


class KbIngestInput(BaseModel):
    """`KbIngestWorkflow` argument (and `prepare_ingest` input): which document
    in which workspace to ingest. The workflow shares no run_id with the run
    engine — ingestion is system-namespace work, not a user run."""

    workspace_id: str
    document_id: str


#: The signal that asks a running `KbIngestWorkflow` to ingest its document
#: once more when this pass ends (knowledge indexing 1.2).
KB_INGEST_RERUN_SIGNAL = "request_rerun"


def ingest_workflow_id(document_id: str) -> str:
    """The one workflow id every ingest of `document_id` runs under
    (knowledge indexing 1.2).

    Every starter uses it: the API's create, re-ingest, re-index and Sync now,
    the sync sweep, a crawl's fan-out and the stranded-document sweep. Temporal
    then refuses a second run while one is in flight, which is what makes two
    clicks one ingest and one set of chunks. Starters that want the document
    read again while it runs send `KB_INGEST_RERUN_SIGNAL` with the start
    (signal-with-start); the running pass picks it up before completing."""
    return f"kb-ingest-{document_id}"


class IngestPlan(BaseModel):
    """What `prepare_ingest` reads from the KB + document rows so the heavy
    `run_ingest` activity can fetch → parse → chunk → embed → upsert without
    another DB round-trip. `source_config` is the KnowledgeSource's config
    (e.g. `{content_ref, mime_type}` for upload, `{url}` for url)."""

    workspace_id: str
    kb_id: str
    document_id: str
    embed_profile: str
    chunk_target_tokens: int
    chunk_overlap_pct: int
    #: P3.1 (D-K3): `auto | heading | fixed | whole`. Defaulted rather than
    #: required so a plan already in flight through Temporal when this shipped
    #: still deserializes — and `auto` is the column's own default, so the
    #: fallback here and the schema say the same thing.
    chunk_strategy: str = "auto"
    #: P3.3: document-level metadata copied onto every chunk this document
    #: produces, so a filter can select by document without a join.
    title: str = ""
    tags: list[str] = Field(default_factory=list)
    #: The document row's own uri — a URL for a fetch, a filename for an
    #: upload. Distinct from `SourceDocument.uri`, which for an upload with
    #: no filename is the object-store key and is no use as a display name.
    uri: str = ""
    #: P3.4 drift guard: what the KB's existing vectors were produced with.
    #: `""`/0 mean "nothing recorded yet" — an empty KB, or one last ingested
    #: before provenance was tracked — and the guard stays quiet for those.
    embed_model: str = ""
    embed_dim: int = 0
    #: P6.1 (D-K7) change detection: what the *last* successful ingest of this
    #: document fetched and under what settings. `""` on both means "nothing
    #: recorded" — a document last ingested before P6.1 — and the skip is
    #: simply never taken for it, so it re-ingests once and records them.
    content_hash: str = ""
    config_fingerprint: str = ""
    #: How many chunks that last ingest produced. Carried so a skipped ingest
    #: can report the count it is leaving in place rather than reporting 0,
    #: which `complete_ingest` would write over the document's real total.
    chunk_count: int = 0
    source_kind: str
    source_config: dict[str, Any] = Field(default_factory=dict)
    #: P7.3 (D-K14/D-K16): the KB's `prep` block — redact / summarize / code.
    #: The per-source override lives in `source_config["prep"]` and is merged
    #: over this one at ingest. Defaulted, so a plan already in flight through
    #: Temporal when this shipped still deserializes and prepares nothing.
    prep: dict[str, Any] = Field(default_factory=dict)
    #: knowledge-plugins C3 (ADR D2): the KB's ingest pipeline — parser,
    #: chunker, enrichers, on_error. `None` is the built-in behaviour, and the
    #: default so a plan already in flight still deserializes.
    pipeline: dict[str, Any] | None = None


class IngestResult(BaseModel):
    chunk_count: int
    embed_dim: int
    #: P6.1: this ingest matched the stored content hash *and* config
    #: fingerprint, so parse/chunk/embed/upsert were skipped and the existing
    #: chunks stand. The document still completes as `ready` — surfaced so the
    #: sweep can say how much of its work was a no-op.
    skipped: bool = False


class KbIngestComplete(BaseModel):
    workspace_id: str
    document_id: str
    chunk_count: int


class KbIngestFail(BaseModel):
    workspace_id: str
    document_id: str
    error: str


# -- P6.1 (D-K7) scheduled re-sync sweep (tamtree-system) ----------------------


class KbSyncDueKb(BaseModel):
    """One knowledge base the sweep found due, and the documents under it worth
    re-fetching.

    Documents are named individually rather than re-derived in the stamping
    activity because the two run at different moments: the scan decides what
    was due *then*, and a document created between scan and stamp belongs to
    the next tick, not this one."""

    workspace_id: str
    kb_id: str
    document_ids: list[str] = Field(default_factory=list)


class KbSyncScan(BaseModel):
    """What one scan found. Empty on a steady-state box where every KB is
    `manual` — the expected result on most installations."""

    kbs: list[KbSyncDueKb] = Field(default_factory=list)


class ConversationQueueSweepInput(BaseModel):
    """`ConversationQueueSweepWorkflow` argument (tamtree-system, chat midturn
    message B4, design §5).

    A waiting message older than `stranded_after_s` whose conversation has no
    running turn missed its advance — the workflow was terminated, the advance
    ran out of retries, or the worker died between start and commit — and is
    started here. One older than `ttl_s` (confirmed 2026-11-05: one hour) is
    expired instead: a queued turn shouldn't wake up a day later. `limit`
    bounds each tick; the rest stay for the next."""

    stranded_after_s: int = Field(default=30, gt=0)
    ttl_s: int = Field(default=3600, gt=0)
    limit: int = Field(default=100, gt=0)


class StrandedRunSweepInput(BaseModel):
    """`StrandedRunSweepWorkflow` argument (tamtree-system, architecture review
    R1 / F1). A run row is committed `queued` and *then* its workflow is
    started; the two cannot be atomic. When the start fails (Temporal down, the
    API pod killed between the two), the row stays `queued` forever and holds
    one of the workspace's concurrency slots. A row older than
    `stranded_after_s` with no workflow behind it is failed, which frees the
    slot. `limit` bounds each tick."""

    stranded_after_s: int = Field(default=600, gt=0)
    limit: int = Field(default=200, gt=0)


class StrandedRunSweepResult(BaseModel):
    failed: int = 0
    # A workflow exists: the worker simply has not picked it up yet.
    started: int = 0


class StrandedRun(BaseModel):
    workspace_id: str
    run_id: str


class ConversationQueueSweepResult(BaseModel):
    expired: int = 0
    recovered: int = 0
    # Waiting behind a turn that is still running: nothing to do yet.
    still_running: int = 0


class ExpiredMessage(BaseModel):
    """A queued message the sweep expired, and the run that was holding its
    place — where its `message_status` goes."""

    workspace_id: str
    run_id: str
    message_id: str


class StrandedConversation(BaseModel):
    """A conversation with a message waiting longer than it should, and the
    pointer as the sweep read it (the advance's compare-and-swap)."""

    workspace_id: str
    conversation_id: str
    pointer: str | None = None


class KbSyncSweepInput(BaseModel):
    """`KbSyncSweepWorkflow` argument (tamtree-system, P6.1).

    `max_kbs` bounds a tick at the *knowledge base* rather than the document,
    so a capped tick never stamps a KB whose documents it only half-enqueued.
    The overflow is not lost: `last_synced_at` is untouched for a KB this tick
    did not reach, so it stays due and sorts ahead of the others on the next
    one (most-overdue-first)."""

    max_kbs: int = Field(default=50, gt=0)


class KbStrandedSweepInput(BaseModel):
    """`KbStrandedSweepWorkflow` argument (tamtree-system, knowledge indexing
    1.4). A document `pending` or `ingesting` with no change for `older_than_s`
    is re-dispatched; `max_documents` bounds one tick."""

    older_than_s: int = Field(default=600, gt=0)
    max_documents: int = Field(default=200, gt=0)


class KbStrandedSweepResult(BaseModel):
    """`found` stranded-looking documents; `started` of them had no live
    ingest and were started again. The rest were already being worked on."""

    found: int = 0
    started: int = 0


class KbSyncSweepResult(BaseModel):
    """How much this tick actually enqueued. `documents` counts ingests
    *started*, not ingests that did work — most of them hit P6.1's hash skip
    and finish without embedding anything, which is the point of the design
    rather than a shortfall."""

    knowledge_bases: int = 0
    documents: int = 0


# -- §20.3 workflow composer (tamtree-system) ----------------------------------


class ComposerTurnInput(BaseModel):
    """`ComposerWorkflow` argument: which composer turn to run, for whom.

    Coordinates only — the definition, the transcript and the grounding
    listings are far too large for Temporal history, so the API parks them in
    the object store under the turn id and the runner reads them from there
    (refs-not-payloads, §6.2). A turn shares no run row with the run engine:
    composing is an editing session, not a run (D-CO5)."""

    turn_id: str
    workspace_id: str
    flow_id: str


class ComposerTurnResult(BaseModel):
    """Counters and coordinates from one turn. The composed definition is
    deliberately absent — it reached the client on `composer_done`, and copying
    a whole flow through history would buy no reader."""

    status: Literal["applied", "no_changes", "failed"] = "no_changes"
    revision: int = 0
    open_items: list[str] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


class ComposerTurnFail(BaseModel):
    """`fail_composer_turn` input — the workflow's error path. The message is
    sanitized by the workflow; the activity publishes it as given."""

    turn_id: str
    workspace_id: str
    message: str


# -- P7.8 skill scan (tamtree-system) ------------------------------------------


class SkillScanInput(BaseModel):
    """`SkillScanWorkflow` argument: which skill version to (re)scan. Shares no
    run_id with the run engine — scanning is system-namespace housekeeping (D6),
    dispatched on skill create/edit and on a workspace policy change (P7.8)."""

    workspace_id: str
    skill_version_id: str


class SkillScanResult(BaseModel):
    """Outcome of one async skill scan: the recorded verdict plus, on a
    clean/pending → quarantined flip, how many agent attachments were detached.
    `skipped` when the version no longer exists (deleted before the scan ran)."""

    skill_version_id: str
    status: Literal["pending", "clean", "quarantined"] = "pending"
    quarantined: bool = False  # true only on the flip *into* quarantine
    detached: int = 0
    findings: int = 0
    skipped: bool = False


class CodePackageResolveInput(BaseModel):
    """`CodePackageResolveWorkflow` argument: which package set to resolve.

    Resolution is system-namespace housekeeping like the skill scan — dispatched
    on flow save, sharing no run row with the run engine. It is the *only* step
    in the Code-node package story that talks to a registry (D-CN3); install and
    execution never do."""

    workspace_id: str
    package_set_id: str


class CodePackageResolveResult(BaseModel):
    """Outcome of one resolution: the locked closure, or why it could not be
    locked. `skipped` when the set was deleted before the job ran."""

    package_set_id: str
    status: Literal["resolving", "ready", "failed"] = "resolving"
    resolved: int = 0
    skipped: bool = False


class CodePackageResolveFail(BaseModel):
    """`mark_resolve_failed` input (the workflow's error path).

    Fail-closed like the skill scan, and for the same reason: a set that could
    not be resolved is marked `failed`, never left looking `ready`. Execution
    against a non-ready set is a plain node error, so an unresolvable package can
    never become an implicit network fetch at run time."""

    workspace_id: str
    package_set_id: str
    error: str


class SkillScanFail(BaseModel):
    """`mark_scan_failed` input (the workflow's error path): a scan that could
    not complete leaves the version `pending` — fail-closed (D6), an unscannable
    version stays non-attachable per the attach checks, never silently clean."""

    workspace_id: str
    skill_version_id: str
    error: str


# -- P6.8 GDPR erase (tamtree-system) -------------------------------------------


class PrivacyEraseInput(BaseModel):
    """`PrivacyEraseWorkflow` argument (tamtree-system, P6.8): erase the
    worker-only LangGraph thread store for a subject's conversations. All other
    stores (runs/steps/object payloads/memories/KB/end_user) are purged
    synchronously by the API — only `threads` requires the ai-worker (§10.3)."""

    workspace_id: str
    conversation_ids: list[str]


# -- P7.4 eval runs (tamtree-system) --------------------------------------------


class EvalRunInput(BaseModel):
    """`EvalRunWorkflow` argument (tamtree-system, P7.4): which `eval_runs`
    row to execute. Everything else (suite, cases, flow coordinates) is read
    activity-side through the `EvalGateway` seam — refs-not-payloads."""

    workspace_id: str
    eval_run_id: str


class EvalPlan(BaseModel):
    """What `load_eval_plan` hands the workflow: the pinned target flow and
    the case ids to fan out. Case payloads (input/assertions) stay
    activity-side — each `run_eval_case` re-reads its case row."""

    workspace_id: str
    eval_run_id: str
    flow_id: str
    flow_version: int
    flow_type: str  # "pipeline" | "crew" — picks the child workflow class
    task_queue: str
    judge_profile_name: str | None = None  # suite override; workspace fallback
    case_ids: list[str] = Field(default_factory=list)


class EvalCaseRunInput(BaseModel):
    """One `run_eval_case` activity invocation: run this case against the
    plan's flow as a fresh child run in simulate mode, then evaluate its
    assertions against the finished run."""

    workspace_id: str
    eval_run_id: str
    case_id: str
    flow_id: str
    flow_version: int
    flow_type: str
    task_queue: str
    judge_profile_name: str | None = None


class CaseRunRefused(BaseModel):
    """`EvalGateway.create_case_run`'s answer when a case can't run at all —
    its test case no longer fits the flow it runs against
    (test-case-configuration K4). The case fails closed with `detail`, the
    same as a refused or failed child run."""

    detail: str


class EvalCaseOutcome(BaseModel):
    """One case's verdict through history: pass/fail plus the per-assertion
    results (small dicts — details are clipped by the evals package). `detail`
    carries a case-level failure reason when the child run itself failed,
    timed out, or could not be evaluated (fail-closed, WS4)."""

    case_id: str
    run_id: str | None = None
    name: str = ""
    passed: bool = False
    weight: float = 1.0
    detail: str | None = None
    results: list[dict[str, Any]] = Field(default_factory=list)


class FinalizeEvalRunInput(BaseModel):
    """`finalize_eval_run` payload: the collected outcomes (the gateway
    computes the weighted suite score and records everything on the
    `eval_runs` row), or the load/dispatch error that failed the eval run."""

    workspace_id: str
    eval_run_id: str
    outcomes: list[EvalCaseOutcome] = Field(default_factory=list)
    error: str | None = None


class EvalRunOutput(BaseModel):
    eval_run_id: str
    status: Literal["succeeded", "failed"]
    score: float = 0.0
    cases: int = 0


# -- P7.5 promotion gates (tamtree-system) --------------------------------------


class PromotionGateItem(BaseModel):
    """One suite gating a publish: the `eval_runs` row created for it and the
    pass threshold. The eval-run rows are created API-side before the workflow
    dispatches (like the P7.4 trigger endpoint), so the workflow only runs each
    `EvalRunWorkflow` and the finalize activity reads its score."""

    eval_run_id: str
    suite_id: str
    threshold: float = 0.9


class PromotionInput(BaseModel):
    """`PromotionWorkflow` argument (tamtree-system, P7.5): gate a candidate
    flow version. Each gate's `EvalRunWorkflow` runs (as a child workflow in
    this namespace), then the finalize activity activates the version when
    every suite scores `>= threshold`, else flips it to `blocked`."""

    workspace_id: str
    flow_id: str
    version_id: str  # candidate flow_versions.id (inserted as status 'pending_gate')
    candidate_version: int
    gates: list[PromotionGateItem] = Field(default_factory=list)


class PromotionGateResult(BaseModel):
    """Per-suite gate breakdown recorded on the `PromotionOutcome`."""

    suite_id: str
    eval_run_id: str
    score: float | None = None
    threshold: float = 0.9
    passed: bool = False


class PromotionOutcome(BaseModel):
    """What `finalize_promotion` returns: whether the candidate was activated
    and the binding (minimum) suite score, plus the per-suite breakdown.
    Fail-closed — a missing/failed eval run never passes its gate."""

    published: bool
    eval_score: float | None = None
    results: list[PromotionGateResult] = Field(default_factory=list)
    # Every gate passed but the promotion approver (licensing S6) held it: the
    # version stays `pending_gate`. Always False in the community edition.
    held: bool = False


# -- P14 T9.2 orphan-binary GC (tamtree-system) ----------------------------------


class BinaryGcInput(BaseModel):
    """`BinaryGcWorkflow` argument (tamtree-system, P14 T9.2): one orphan-scratch
    sweep. `ttl_days` must exceed the maximum run/conversation lifetime so a
    still-dereferenceable `BinaryRef` (live in run output or a parked crew) is
    never reclaimed — the sweep is TTL-based, not reference-traced.
    `max_deletes` bounds one sweep so a large backlog drains over several ticks
    (None = unbounded)."""

    ttl_days: float = 30.0
    max_deletes: int | None = None


class BinaryGcResult(BaseModel):
    """How many orphan `ws/{ws}/binary/{id}` objects the sweep reclaimed, and
    (AD1.1) how many `ws/{ws}/assets/{id}/` prefixes it dropped for having no
    `assets` row."""

    deleted: int = 0
    assets_deleted: int = 0
    run_binaries_deleted: int = 0  # AD2.3: `ws/{ws}/runs/{run}/binary/{id}` of finished runs


# -- AD3.4 asset trash purge + AD4 retention (tamtree-system) --------------------


class AssetTrashPurgeInput(BaseModel):
    """`AssetTrashPurgeWorkflow` argument: one daily trash sweep. Trashed assets
    older than `trash_days` are deleted for good (D7); `max_per_workspace`
    bounds each step per workspace so a backlog drains over several ticks."""

    trash_days: float = 30.0
    max_per_workspace: int = 500


class AssetTrashPurgeResult(BaseModel):
    trashed: int = 0  # run outputs retention moved to the trash
    purged: int = 0  # trashed assets deleted with their bytes


class AssetExpiryInput(BaseModel):
    """`AssetExpiryWorkflow` argument: one hourly expiry sweep (H1).
    `max_per_workspace` bounds it so a backlog drains over several ticks."""

    max_per_workspace: int = 500


class AssetExpiryResult(BaseModel):
    expired: int = 0  # assets past `expires_at` moved to the trash


# -- OB-T1 persisted-trace retention (tamtree-system) ----------------------------


class TraceRetentionInput(BaseModel):
    """`TraceRetentionWorkflow` argument (tamtree-system, OB-T1): one daily
    sweep of `run_events` past each workspace's `trace_retention_days` window.
    `max_deletes_per_workspace` bounds a single tick so a large backlog drains
    over several days rather than holding one long transaction — the cutoff
    makes every tick idempotent."""

    max_deletes_per_workspace: int = 50_000


class TraceRetentionResult(BaseModel):
    """How many expired rows the daily retention sweep deleted."""

    deleted: int = 0
    # D-E7: the same tick expires `error_reports`, whose window is a
    # deployment setting rather than a per-workspace one (they are operator
    # data, not tenant data — see migration 0083).
    error_reports_deleted: int = 0


# -- OB2-T6 §10.4 partition maintenance (tamtree-system) -------------------------


# -- OB2-T9 guardrail drift (tamtree-system) -------------------------------------


class GuardrailDriftInput(BaseModel):
    """`GuardrailDriftWorkflow` argument (tamtree-system, OB2-T9). Empty by
    design: every threshold is per workspace and read at target-listing time,
    so a tick carries no policy of its own — which is what lets an owner change
    a threshold without touching the Schedule."""


class GuardrailDriftTarget(BaseModel):
    """One workspace worth a drift pass, with its thresholds resolved from the
    workspace settings (defaults: a 7-day window, a doubling, ten firings).

    The thresholds travel *with* the target so the per-workspace activity is a
    pure function of its input — a setting changed mid-tick cannot make one
    workspace's pass disagree with the alert it writes."""

    workspace_id: str
    window_days: int = 7
    factor: float = 2.0
    min_events: int = 10


class GuardrailDriftTargets(BaseModel):
    targets: list[GuardrailDriftTarget] = Field(default_factory=list)


class GuardrailDriftResult(BaseModel):
    """Which (detector, flow, version) alerts *rose* this pass —
    `"{detector}:{flow_id}:{version}"`. Already-alerting pairs are not
    re-reported: the alert is edge-triggered, and so is this list."""

    alerts: list[str] = Field(default_factory=list)


class GuardrailDriftTickResult(BaseModel):
    workspaces: int = 0
    alerts: int = 0


class PartitionMaintenanceInput(BaseModel):
    """`PartitionMaintenanceWorkflow` argument (tamtree-system, OB2-T6): one
    tick that creates whatever monthly partition the §10.4 tables are missing.
    `months_ahead` is the lookahead beyond the current month — two months of
    slack means an outage lasting the rest of a month still comes back to a box
    whose next partition is already there."""

    months_ahead: int = 2


class PartitionMaintenanceResult(BaseModel):
    """How many partitions this tick created — 0 on a steady-state box, so a
    non-zero count is the month roll (or a restore) becoming visible."""

    created: int = 0
    # R5: month spend totals the daily tick found wrong and corrected. Non-zero
    # means some ledger write bypassed the trigger (or a hand edit).
    month_totals_corrected: int = 0
    # R13: `flow_run_days` rows (the listings' run statistics) the tick found
    # wrong and corrected. Non-zero means a runs write bypassed the triggers.
    flow_run_days_corrected: int = 0
    # Expired idempotency keys (stored tool results) deleted by this tick.
    idempotency_keys_deleted: int = 0


class SearchReconcileInput(BaseModel):
    """`SearchReconcileWorkflow` argument (tamtree-system, search-box S1): the
    nightly pass that repairs the `search_documents` index. Triggers keep it
    current in the write's own transaction; this inserts rows a trigger never
    wrote and deletes rows whose entity is gone, workspace by workspace."""


class SearchReconcileResult(BaseModel):
    """What one reconcile fixed. Both counts are 0 on a healthy box, so a
    non-zero one means some write path slipped past the triggers."""

    workspaces: int = 0
    inserted: int = 0
    deleted: int = 0


# -- D16 App Runtime reconciliation (tamtree-system) ---------------------------


class RuntimeSweepInput(BaseModel):
    """`WorkspaceRuntimeSweepWorkflow` argument (tamtree-system, D16 batch 3).

    `max_runtimes` bounds a tick at the workspace. Nothing is lost by the cap:
    a runtime this tick did not reach is still actionable on the next one, and
    the scan orders by how stale each row is, so the ones waiting longest go
    first rather than the ones whose ids sort first."""

    max_runtimes: int = Field(default=100, gt=0)


class RuntimeSweepScan(BaseModel):
    """The workspaces whose runtimes need the reconciler's attention this tick —
    every row that is not `ready`, plus the `ready` ones whose health report has
    aged past the interval.

    Only ids travel: the reconcile activity re-reads the row it is about to act
    on, because a scan is a snapshot and acting on a snapshot is how a runtime
    someone released thirty seconds ago gets provisioned again."""

    workspace_ids: list[str] = Field(default_factory=list)


class RuntimeReconcileInput(BaseModel):
    """One workspace's runtime, reconciled: desired state applied to the
    cluster, the pod dialed, observed state written back."""

    workspace_id: str


class RuntimeReconcileResult(BaseModel):
    """What the row says after this reconcile.

    `changed` is whether the status moved, which is what a tick reports and what
    an operator watching a rollout actually wants to see; a steady-state fleet
    reconciles every runtime and changes none of them."""

    workspace_id: str
    status: str
    changed: bool = False
    reason: str | None = None


class EgressGatewayResult(BaseModel):
    """One tick's fleet-wide egress policy render (D16 batch 5).

    `applied` is false far more often than it is true, and that is the healthy
    state: the gateway is only asked to converge when a workspace's allowlist or
    the set of workspaces with a runtime actually changed. Every apply rolls a
    pod that sits on every tenant's egress path, so a tick that reports
    `applied=False` is the sweep declining to do that for no reason."""

    workspaces: int = 0
    applied: bool = False


class RuntimeSweepResult(BaseModel):
    """How much one tick touched. `failed` counts runtimes whose reconcile
    raised — the sweep continues past them rather than abandoning the fleet for
    one unreachable pod, and the count is what makes that visible."""

    scanned: int = 0
    reconciled: int = 0
    changed: int = 0
    failed: int = 0
    #: The fleet-wide half: how many workspaces the gateway now holds policy
    #: for, and whether this tick had to tell it anything.
    gateway_workspaces: int = 0
    gateway_applied: bool = False


# -- D16 Pipeline B: App image builds (tamtree-system) -------------------------


class AppBuildSweepInput(BaseModel):
    """`AppBuildSweepWorkflow` argument (tamtree-system, D16 batch 6).

    `max_versions` bounds a tick. A workspace that publishes twenty Apps in a
    minute does not get to occupy the fleet's builder: what this tick does not
    reach stays actionable, and the scan orders by publish time, so the queue is
    first-come rather than whichever ids sort first."""

    max_versions: int = Field(default=20, gt=0)


class AppBuildTarget(BaseModel):
    """One version worth building, as the scan found it.

    Carries the workspace as well as the version because everything downstream
    is workspace-scoped — the row is read under RLS and the image is pushed
    under the tenant's own registry prefix. A version id on its own would make
    the build activity guess at the scope it must be sure of."""

    workspace_id: str
    version_id: str


class AppBuildScan(BaseModel):
    """The versions Pipeline B should build this tick: everything `pending`,
    plus `building` rows whose worker went away mid-build.

    Only references travel. The build activity re-reads the row it is about to
    act on and claims it there, so two workers scanning the same tick still
    build a version once."""

    targets: list[AppBuildTarget] = Field(default_factory=list)


class AppBuildInput(BaseModel):
    """One App version, built: context fetched, image built, scanned, pushed,
    and the outcome written back through the engine's column-scoped grant."""

    workspace_id: str
    version_id: str


class AppBuildResult(BaseModel):
    """What the version row says after this build.

    `status` is the version's, not the tick's — `ready`, `failed`, or the status
    it still has because the build was not this worker's to make (another worker
    claimed it, or the packages it depends on are still resolving). `reason` is
    what the publisher will read on the App's page, so it is a sentence rather
    than a code."""

    version_id: str
    status: str
    image_digest: str | None = None
    reason: str | None = None


class AppImageGcInput(BaseModel):
    """`AppImageGcWorkflow` argument (tamtree-system, D16 batch 6, REM-7).

    Deliberately empty. What survives a collection is decided from the database
    — what a flow still pins, what is recent, what is still building — and a
    knob here would be a second place to express a policy that already has
    one."""


class AppImageGcResult(BaseModel):
    """How many image tags this collection deleted. Zero is the steady state:
    images are only collected when a version falls out of both the recent window
    and every flow that pinned it."""

    deleted: int = 0


class AppBuildSweepResult(BaseModel):
    """How much one tick built. `failed` counts builds whose activity raised —
    a wedged BuildKit is not a reason to abandon the queue, and the count is
    what makes the difference between "nothing to build" and "nothing could be
    built" visible."""

    scanned: int = 0
    built: int = 0
    ready: int = 0
    failed: int = 0
    # D-RT10 (a). The same tick that builds an image is the tick that gives the
    # version a pod, because they are two halves of one promise — a publish
    # becomes *runnable*, not merely built. Defaulted, so a workflow history
    # written before this existed still deserialises.
    deployed: int = 0
    retired: int = 0


class AppDeploymentReconcileResult(BaseModel):
    """What one App-deployment sweep changed (D16 batch 6, D-RT10 (a)).

    Counts rather than a list of releases: the sweep converges on a desired set,
    so the operational question is whether it is still moving, not which App
    moved this time. `failed` is what separates "nothing to do" from "nothing
    could be done" — the distinction a quiet tick would otherwise hide.
    """

    installed: int = 0
    removed: int = 0
    failed: int = 0


# -- P7.6 online quality (tamtree-system) ----------------------------------------


class OnlineEvalTickInput(BaseModel):
    """`OnlineEvalWorkflow` argument (tamtree-system, P7.6): one scheduled
    sampling tick. The lookback doubles the schedule interval so a skipped
    tick (overlap policy, worker outage) never leaves an unsampled gap — the
    sampler's NOT EXISTS anti-join keeps re-sampling idempotent."""

    lookback_hours: float = 2.0


class OnlineEvalTarget(BaseModel):
    """One workspace with online sampling enabled (`online_eval_sample_pct`
    workspace setting > 0), with its drift threshold."""

    workspace_id: str
    sample_pct: float
    drift_delta: float = 0.1


class OnlineEvalTargets(BaseModel):
    targets: list[OnlineEvalTarget] = Field(default_factory=list)


class OnlineSampleRunsInput(BaseModel):
    workspace_id: str
    sample_pct: float
    lookback_hours: float


class OnlineSampleRun(BaseModel):
    """One sampled prod run to judge: its pinned flow coordinates come along
    so the rollup keys on (flow, version) without re-reading the runs row."""

    run_id: str
    flow_id: str
    flow_version: int


class OnlineSampleBatch(BaseModel):
    workspace_id: str
    runs: list[OnlineSampleRun] = Field(default_factory=list)


class OnlineJudgeInput(BaseModel):
    workspace_id: str
    run: OnlineSampleRun


class OnlineJudgeOutcome(BaseModel):
    """One judged sample as recorded on `online_eval_samples`: a 0..1
    normalized judge score, or the error that kept it unscored (fail-soft —
    online eval is observability, never enforcement)."""

    run_id: str
    score: float | None = None
    error: str | None = None


class OnlineRollupInput(BaseModel):
    workspace_id: str
    drift_delta: float


class OnlineRollupResult(BaseModel):
    """What `rollup_quality` returns: how many (flow, version, day) rollups
    were recomputed and which flow versions newly crossed the drift threshold
    this tick (`"{flow_id}:{version}"` — already-alerting versions are not
    re-reported)."""

    rollups: int = 0
    drift_alerts: list[str] = Field(default_factory=list)


class OnlineEvalTickResult(BaseModel):
    workspaces: int = 0
    sampled: int = 0
    judged: int = 0
    drift_alerts: int = 0


# §6.7 / D4 — what a persisted `$vars` snapshot may cost.
#
# **Storage-time, and only storage-time.** The live run is untouched: a value
# trimmed here is still whole in the workflow's state, still resolves whole in
# the next step's `{{ $vars['x'] }}`, and still arrives whole at whatever reads
# it. What is capped is the copy kept so a person can *watch* the run — and a
# payload that needs to survive intact has the object store, which is the
# argument that lets these numbers be small.
#
# The per-value half is deliberately generous rather than exact: the architect
# analysis §3.1 prefers truncating at render time, and it is right that a reader
# is the one who knows how much they want to see. The reason a storage-time
# floor exists at all is that a snapshot is written **per step**, so an
# untrimmed 2 MB variable is 2 MB on every step of every run — a cost the
# renderer cannot undo. So: trim generously here to bound the multiplication,
# and let the pane trim again for the reader.
MAX_VARIABLES_BYTES = 32 * 1024
MAX_VARIABLE_VALUE_BYTES = 1024
TRUNCATION_MARKER = "…truncated"


def _too_big(value: Any, limit: int) -> bool:
    """Whether `value` is too large — or too strange — to persist.

    **No `default=`.** A fallback encoder would let a value the *store* cannot
    serialize pass this check and fail later, inside the transaction that
    records a step which has already run. `$vars` should be JSON-native by the
    time it reaches here (it crosses Temporal history and is coerced against the
    flow's declared types), so this branch is a belt rather than a route — but
    it is the belt that keeps one odd value from costing the whole write.
    """
    try:
        return len(json.dumps(value).encode()) > limit
    except (TypeError, ValueError):
        return True


def capped_variables(variables: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """One step's `$vars` snapshot, trimmed to what is worth persisting (D4).

    Two passes, because the two caps answer different questions. **Per value**
    (1 KB): a single variable holding a whole API response is the common way a
    snapshot gets large, and replacing that one value keeps every other
    variable readable. **Per snapshot** (32 KB): the backstop for many small
    variables, where no single one is the culprit.

    A trimmed value becomes the marker string rather than a shortened version of
    itself. A JSON object cut at a byte boundary is not a smaller object, it is
    a broken one, and a reader who cannot tell the difference will trust it —
    the same whole-or-nothing rule the test-data fixture applies. The name and
    the fact that *something* was there both survive, which is what makes the
    pane able to say "this existed and was too big to keep" instead of implying
    the variable was unset.

    `None` in, `None` out: never captured stays never captured.
    """
    if variables is None:
        return None
    capped = {
        name: TRUNCATION_MARKER if _too_big(value, MAX_VARIABLE_VALUE_BYTES) else value
        for name, value in variables.items()
    }
    if not _too_big(capped, MAX_VARIABLES_BYTES):
        return capped
    # Still over after the per-value pass: many small variables rather than one
    # large one. Drop values, keep every name — which of them existed is the
    # half a reader can still act on, and it is the half that stays small.
    return dict.fromkeys(capped, TRUNCATION_MARKER)


# D16 (F): the storage cap on a step's captured output. `cap_logs` in
# `tamtree_exec.code_execution` already trims what a *Code launcher* produces to
# the same shape — but that is the producer's cap, applied inside one node's
# runtime, and `report_logs` is open to any node. This is the store's own floor,
# so the numbers agreeing with the launcher's is a convenience rather than a
# coupling.
MAX_LOG_LINES = 200
MAX_LOG_BYTES = 64 * 1024
LOGS_TRUNCATED_MARKER = "…earlier output truncated"


def capped_logs(lines: Sequence[str] | None) -> list[str] | None:
    """One step's captured output, trimmed to what is worth persisting (D16 F).

    **The tail is kept, not the head.** The last thing a failing step printed is
    the line next to the failure; the first is boilerplate. This is the opposite
    of `capped_variables`, which keeps every name — a snapshot has no ordering
    to privilege and logs are nothing but ordering.

    Over-cap prepends a plain-language marker rather than silently shortening,
    so a reader can tell "it printed this much" from "this is where we stopped
    keeping it". Byte cap first, then lines: a single enormous line has to be
    bounded before counting lines means anything.

    `None` in, `None` out: never captured stays never captured, and `[]` — a
    step that ran code and printed nothing — is preserved as the measured fact
    it is.
    """
    if lines is None:
        return None
    kept = list(lines)
    truncated = False
    if len(kept) > MAX_LOG_LINES:
        kept = kept[-MAX_LOG_LINES:]
        truncated = True
    # Walk backwards accumulating sizes rather than re-joining the whole list
    # per dropped line: this runs on every step of every run, and the quadratic
    # spelling is only invisible until someone prints in a loop.
    budget = MAX_LOG_BYTES
    first_kept = len(kept)
    for index in range(len(kept) - 1, -1, -1):
        cost = len(kept[index].encode("utf-8", "replace")) + 1  # + the newline
        if cost > budget:
            break
        budget -= cost
        first_kept = index
    if first_kept == len(kept) and kept:
        # One line on its own over the whole budget — a printed JSON blob is the
        # ordinary way this happens. Keep its tail rather than returning the
        # marker alone: a line cut mid-character is still readable prose, unlike
        # the JSON object `capped_variables` refuses to shorten, and dropping it
        # would leave a step that printed something looking like one that did
        # not.
        kept = [kept[-1].encode("utf-8", "replace")[-MAX_LOG_BYTES:].decode("utf-8", "replace")]
        return [LOGS_TRUNCATED_MARKER, *kept]
    if first_kept > 0:
        kept = kept[first_kept:]
        truncated = True
    return [LOGS_TRUNCATED_MARKER, *kept] if truncated else kept


# 2.8.0 (B2): the storage cap on a step's findings. Count first, because a
# function that checks every frame can report thousands; then each finding's
# own size, because `message` and `at` are the function's to fill.
MAX_FINDINGS = 100
MAX_FINDING_MESSAGE = 2000
MAX_FINDING_AT_BYTES = 2048
_FINDING_RANK = {"error": 0, "warning": 1, "info": 2}


def capped_findings(findings: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]] | None:
    """One step's findings, trimmed to what is worth persisting.

    **Errors are kept first**, then warnings, then info, each in the order the
    step reported them. When the count is over, the ones dropped are the least
    severe, and a closing `info` finding says how many went, so a reader can
    tell "it found 100 things" from "we kept 100". A message is clipped, and an
    `at` too big to be a locator is dropped rather than cut, because half a
    JSON object is not a locator either.

    `None` in, `None` out, as `capped_logs`.
    """
    if findings is None:
        return None
    ordered = sorted(findings, key=lambda f: _FINDING_RANK.get(str(f.get("level")), 3))
    kept: list[dict[str, Any]] = []
    for finding in ordered[:MAX_FINDINGS]:
        trimmed = dict(finding)
        message = str(trimmed.get("message", ""))
        if len(message) > MAX_FINDING_MESSAGE:
            trimmed["message"] = message[: MAX_FINDING_MESSAGE - 1] + "…"
        at = trimmed.get("at")
        if at is not None and len(json.dumps(at, default=str)) > MAX_FINDING_AT_BYTES:
            trimmed.pop("at")
        kept.append(trimmed)
    dropped = len(ordered) - len(kept)
    if dropped > 0:
        kept.append(
            {
                "level": "info",
                "message": f"{dropped} more finding{'s' if dropped != 1 else ''} not kept",
            }
        )
    return kept


# run-detail-usefulness W2: the storage cap on a step's output preview. A row
# in the run tree has one line to say what the step produced, so a few fields
# of the first item is all a preview can show; the whole output stays in the
# object store behind `output_ref`, one click away.
MAX_PREVIEW_FIELDS = 8
MAX_PREVIEW_VALUE_CHARS = 120


def capped_output_preview(
    outputs: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any] | None:
    """The first item a step produced, trimmed to what one row can show (W2).

    Taken from `main` when it has items, else from the first port that does
    (in name order, so the same output always previews the same item). Only
    the item's `json` is kept: an attachment has no line to print.

    A long string is clipped with `…`, because a cut string is still a string;
    a nested value too big for the cap becomes `TRUNCATION_MARKER`, because
    half an object is not an object (the `capped_variables` rule). Fields past
    `MAX_PREVIEW_FIELDS` are dropped: one line never reaches them.

    Written per step, so it is computed from the document already in memory
    rather than read back from the store. `None` when nothing was produced, or
    when the first item carries no fields.
    """
    port = "main" if outputs.get("main") else next((p for p in sorted(outputs) if outputs[p]), None)
    if port is None:
        return None
    fields = outputs[port][0].get("json") or {}
    if not isinstance(fields, Mapping) or not fields:
        return None
    preview: dict[str, Any] = {}
    for name, value in list(fields.items())[:MAX_PREVIEW_FIELDS]:
        if isinstance(value, str):
            if len(value) > MAX_PREVIEW_VALUE_CHARS:
                value = value[: MAX_PREVIEW_VALUE_CHARS - 1] + "…"
        elif _too_big(value, MAX_PREVIEW_VALUE_CHARS):
            value = TRUNCATION_MARKER
        preview[str(name)] = value
    return preview

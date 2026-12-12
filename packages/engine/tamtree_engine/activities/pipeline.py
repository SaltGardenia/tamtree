"""§6.5 pipeline activities. All I/O lives here — the workflow only ever
sees `WorkflowPlan` and `StepResult` (refs-not-payloads, §6.2). Node
implementations resolve exclusively through `RuntimeContext.registry`
(§20.2 rule 4); node outputs persist to the object store under
deterministic per-(run, node) keys so retries stay idempotent.
"""

import asyncio
import contextlib
import contextvars
import dataclasses
import functools
import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, NoReturn, cast

import httpx
import jsonschema
from tamtree_kernel import AuditEntry, FlowDefinition, NodeInstance
from tamtree_kernel.contract import output_schema
from tamtree_kernel.errors import RunError, TamtreeRunError, classify
from tamtree_kernel.events import (
    AwaitingHumanEvent,
    RunCompleteEvent,
    RunFailedEvent,
    StepCompleteEvent,
    StepStartEvent,
    StepWaitingEvent,
    TokenEvent,
)
from tamtree_kernel.guardrails import DEFAULT_DETECTOR_TIMEOUT_S, GuardrailEventRecord
from tamtree_kernel.ids import uuid7
from tamtree_kernel.pricing import CostSource, PriceRow, resolve_cost, weakest_source
from tamtree_kernel.tools import accepts_binary_store
from tamtree_plugin_sdk import (
    AssetStore,
    BinaryRef,
    EnvelopeBinary,
    Item,
    NodeConfigurationError,
    NodeManifest,
    StepExecutionError,
)
from tamtree_plugin_sdk.extensions import CredentialProvider, GuardrailContext, GuardrailDetector
from tamtree_plugin_sdk.functions import FunctionProvider
from tamtree_plugin_sdk.http_client import (
    ResponseTooLargeError,
    SafeHttpClient,
    check_egress_host,
    credential_auth_headers,
)
from tamtree_plugin_sdk.records import RecordSource
from tamtree_plugin_sdk.suspension import (
    CallbackWait,
    PollOutcome,
    PollWait,
    ResumeEvent,
    ResumeHandle,
    StepSuspended,
    can_poll,
    can_resume,
    raise_suspended,
)
from tamtree_plugin_sdk.tools import ToolLimits, ToolResult, ToolRuntime, ToolSpec
from temporalio import activity
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory

from tamtree_engine.activities.boundary import (
    findings_detail,
    run_error_boundary,
    worker_misconfigured,
)
from tamtree_engine.activities.guardrails import StepGuard, build_step_guard
from tamtree_engine.assets import (
    DbAssetStore,
    expire_assets,
    finished_run_ids,
    live_asset_keys,
    sweep_asset_trash,
)
from tamtree_engine.digest import DigestHandle, DigestSignaller
from tamtree_engine.expressions import ExpressionError, ExpressionScope, resolve, resolve_string
from tamtree_engine.external_binaries import binary_link, materialize_binary, resolve_binary
from tamtree_engine.graph import (
    DEFAULT_CREW_LEAD_TYPES,
    ExecutionPlan,
    SideEffectMode,
    blocked_step_message,
    coerce_variable_updates,
    data_edges,
    pin_output_doc,
    scoped_plan,
    side_effect_mode,
)
from tamtree_engine.models import (
    ApprovalPark,
    AssetExpiryInput,
    AssetExpiryResult,
    AssetTrashPurgeInput,
    AssetTrashPurgeResult,
    BinaryGcInput,
    BinaryGcResult,
    CollectLoopIterationInput,
    CrewStage,
    DeliveryRequest,
    EmitOutputInput,
    ErrorRunInput,
    EvaluateLoopConditionInput,
    FinalizeLoopOutputInput,
    FinalizeRunInput,
    LoopCollected,
    LoopStage,
    NodeRole,
    NodeStepInput,
    ParkForApprovalInput,
    PartitionMaintenanceInput,
    PartitionMaintenanceResult,
    PersistCrewNodeOutputInput,
    PersistErrorOutputInput,
    PersistSubflowNodeOutputInput,
    PlanEdge,
    PlanNode,
    PolledRunSpec,
    PolledTrigger,
    PollFireInput,
    PollSampleInput,
    PollSampleOutcome,
    PrepareWaitInput,
    PublishedFlow,
    RecordPollErrorInput,
    ResumeFromApprovalInput,
    ResumeStepInput,
    ResumeTokenRequest,
    ResumeTokenSweepInput,
    ResumeTokenSweepResult,
    RunInput,
    RunOptions,
    RunOutput,
    ScheduleFireInput,
    SearchReconcileInput,
    SearchReconcileResult,
    StageCrewInput,
    StageLoopIterationInput,
    StageSubflowInput,
    StepRecord,
    StepResult,
    StepTestInput,
    StepTestResult,
    SubflowStage,
    SuspensionInfo,
    TraceRetentionInput,
    TraceRetentionResult,
    TriggeredRun,
    WaitingStepInput,
    WorkflowPlan,
    capped_findings,
    capped_logs,
    capped_output_preview,
    capped_variables,
    untrusted_trigger,
)
from tamtree_engine.polling import (
    PER_ITEM_RUN_CAP,
    FeedTooLargeError,
    diff_poll_items,
    sample_poll_items,
)
from tamtree_engine.runtime import TQ_DEFAULT, RuntimeContext
from tamtree_engine.sent import redact_sent
from tamtree_engine.step_overrides import apply_step_overrides
from tamtree_engine.stores import (
    AgentSource,
    DeclarativeNodeGate,
    FlowProvider,
    GuardrailGateway,
    Indexer,
    ModelResolver,
    ObjectStore,
    Retriever,
    SkillSource,
    WorkspaceObjectStore,
    draft_definition_key,
    gc_orphan_objects,
    nested_trigger_input_key,
    run_options_key,
    run_scratch_key,
    step_output_key,
    trigger_input_key,
)
from tamtree_engine.suspension import poll_state_key, resume_event_from_doc

if TYPE_CHECKING:
    from tamtree_kernel.events import RunEvent

    from tamtree_engine.stores import ResumeTokenStore

__all__ = [
    "APPROVAL_NODE_TYPES",
    "CREW_NODE_TYPES",
    "LOOP_NODE_TYPES",
    "SUBFLOW_NODE_TYPES",
    "SUBWORKFLOW_TRIGGER_TYPES",
    "WAIT_NODE_TYPES",
    "PipelineActivities",
]

# Reserved core node types the workflow treats specially (§6.3): Wait is a
# durable timer, crews run as child workflows (crew-as-node, P4.10b), and
# sub-workflows run as child pipelines (P9.2). The utility-node package
# registers all of them under these names.
WAIT_NODE_TYPES = frozenset({"tamtree.wait"})
CREW_NODE_TYPES = frozenset({"tamtree.crew"})
SUBFLOW_NODE_TYPES = frozenset({"tamtree.subworkflow"})

# §WS2 Loop: the same child-pipeline machinery, run once per pass. Reserved for
# the same reason — the workflow, not an activity, decides how many times.
LOOP_NODE_TYPES = frozenset({"tamtree.loop"})
# §6.8 in a pipeline: the run parks on a person's decision. Reserved for the
# same reason Wait is — the workflow, not an activity, holds the park, because
# only workflow code can wait durably for a signal at zero compute.
APPROVAL_NODE_TYPES = frozenset({"tamtree.approval"})
# How long a gate waits by default when the author leaves the field empty. The
# manifest carries the same number; this is the parse-side floor for a stored
# definition that predates the param or has it blank.
DEFAULT_APPROVAL_TIMEOUT_S = 86400.0
# D-L7: a pass costs roughly a dozen history events (stage, child, collect, and
# in `while` mode a condition), so 500 passes stays comfortably inside
# Temporal's limits and `PipelineWorkflow` still never needs Continue-As-New.
MAX_LOOP_ITERATIONS = 500
MAX_LOOP_BATCH_SIZE = 1000
# The trigger a callable sub-workflow must carry (P9.2): it receives the
# parent's staged items and declares the `input_schema` contract.
SUBWORKFLOW_TRIGGER_TYPES = frozenset({"tamtree.subworkflow_trigger"})


#: SEC-F3/§6.8 refusal, one wording for both ends. `tamtree_ai`'s `nodes.py`
#: raises the same sentence from the Agent step's own tool partition, which
#: fires before any model call; this copy is `ctx.run_tool`'s second line of
#: defence. Duplicated rather than shared because `packages/engine` does not
#: depend on `packages/ai` (§20.2) — if you edit one, edit the other.
def _autonomy_refusal(tool_ids: list[str]) -> str:
    listed = ", ".join(tool_ids)
    return (
        f"tool {listed} changes things outside this run and needs approval,"
        ' and a pipeline agent step has no way to ask — turn on "Runs without'
        ' asking" for it on the agent, or use a crew for approval-gated work'
    )


# The envelope a `tamtree.return` step stamps on its items, which is how a body
# declares what it produced instead of having it guessed at. Spelled out here
# rather than imported: the engine does not depend on `tamtree_nodes` (rule 7,
# vendor neutrality), which is the same reason the node *types* above are
# literals. `utility.RETURN_KEY` is the other half and must not drift —
# `test_return_key_matches_the_engine` pins them together.
RETURN_KEY = "_return"

# Keys `triggers.config` carries that are the *platform's*, not the author's
# declared params (H8). Everything else in the row is a param the spec's
# operation may template, so the two have to be separable — and stating the
# platform's set is the only direction that stays correct as params are added.
_POLL_CONFIG_KEYS = frozenset(
    {
        "node_id",
        "credentials",
        "declarative_type",
        "dedupe_key",
        "items_path",
        "filter",
        "fire_mode",
        "interval_minutes",
        "jitter_seconds",
        "overlap",
        "catchup_minutes",
        "url",
        "input_schema",
        "records_trigger",
    }
)

# sheet-records SR4.1: the node a `records_trigger` row's poll asks.
_RECORDS_TRIGGER = "tamtree.records_trigger"

#: resume-plan R6: a precompleted step's planner source, as its row records it.
_STAND_IN: dict[str, Literal["recorded", "case", "pinned"]] = {
    "recorded": "recorded",
    "mocked": "case",
    "pinned": "pinned",
}


# A node step is scheduled with `heartbeat_timeout=30s` (`workflows.py`), which
# exists so a crashed worker is noticed in 30 s rather than after the whole
# `start_to_close` window. But `_execute_step` used to heartbeat only on entry
# and on return, so that 30 s doubled as an undocumented ceiling on how long a
# node may run — it killed any step slower than 30 s regardless of the author's
# `timeout_s` (default 120 s, and the Media node's own ffmpeg budget is 300 s).
# Confirmed by a prod-mode run against a real Temporal, not just read off the
# code. The fix is the standard long-activity pattern: heartbeat from a
# background task for as long as the node is running, so crash detection keeps
# its 30 s and duration is bounded by `timeout_s` alone.
_STEP_HEARTBEAT_S = 10.0

# Expired idempotency keys the daily maintenance tick deletes at most. A
# backlog past this clears over the following days rather than in one long
# statement.
IDEMPOTENCY_SWEEP_BATCH = 50_000

# How many upstream output docs a `$node` step fetches from the object store
# at once: enough to hide per-request latency, few enough not to open a
# connection per node of a large flow.
_NODE_ITEMS_FAN_OUT = 8

#: Where a top-level crew turn's answer is kept (chat run grouping A7): the
#: lead's step id, which its `llm_call` events already carry as `step_id`.
CREW_ANSWER_NODE_ID = "crew"

# V4.3: an approval gate lists at most this many attachments for its reviewer
# to inspect, and a `subject` line at most this long — both ride the
# `awaiting_human` event and the decision's audit row, so both are bounded.
_APPROVAL_PREVIEW_LIMIT = 6
_APPROVAL_SUBJECT_MAX = 300


@contextlib.asynccontextmanager
async def _heartbeating(interval_s: float) -> AsyncIterator[None]:
    """Heartbeat the current activity every `interval_s` for the duration of the
    block. Only valid inside an activity (both `_execute_step` callers are
    activities). Heartbeating with no heartbeat timeout set — the dev-mode
    scheduling path — is a no-op server-side, so this needs no dev branch."""

    async def beat() -> None:
        while True:
            await asyncio.sleep(interval_s)
            activity.heartbeat()

    task = asyncio.ensure_future(beat())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


# §17.13 (D-CF11): the node attempt this step activity is running, when it is
# not Temporal's own counter — a step the workflow re-dispatched after a
# resumed half failed (`attempt_base`), or the `finish_node`/`poll_node` half of
# a suspended step, which belongs to the attempt that suspended. Set per step
# activity; each activity runs in its own task, so it never leaks between them.
_STEP_ATTEMPT: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "tamtree_step_attempt", default=None
)


# Step Workbench 1.6 (D11): set while `test_step` runs a step ephemerally. The
# step machinery is the pipeline's own — same loading, guard, node execution,
# failure envelope — but every record it would write lands here instead of on a
# run row, and nothing is published, because a Test step is not a run.
_EPHEMERAL_RECORDS: contextvars.ContextVar[list[StepRecord] | None] = contextvars.ContextVar(
    "tamtree_ephemeral_records", default=None
)


_NEEDS_REAL_RUN = (
    "This step waits for a callback or a poll, so it can't finish in a Test step."
    " Run it in a real run instead."
)


class StepNeedsRealRun(NodeConfigurationError):
    """A step that waits for a callback or a poll cannot finish inside a Test
    step (D11): the editor starts a real `scope=step` run instead."""


def _attempt() -> int:
    """Decision 5: which try of this step is running, from Temporal itself.

    A node's retry budget is an activity retry policy
    (`workflows._retry_policy_for`), so `activity.info().attempt` is already
    exactly the node attempt — 1-based, and incremented for an attempt lost to a
    worker crash as well as for one that raised, which is right: those tokens
    were spent either way.

    Stamped in `_record_step` rather than at the ten `StepRecord(...)` call
    sites: one funnel means no site can be added later that forgets, and the
    record stays a plain value object the tests can build without a Temporal
    context. Outside an activity — a direct store call in a test, a store used
    from the server — there is no attempt to read and 1 is the honest answer.
    """
    override = _STEP_ATTEMPT.get()
    if override is not None:
        return override
    return activity.info().attempt if activity.in_activity() else 1


def _duration(seconds: float) -> str:
    """`90 s`, `45 min`, `1 h`, `2 d` — the wait in a timeout sentence, in the
    largest unit it is a whole number of."""
    whole = round(seconds)
    for unit, size in (("d", 86_400), ("h", 3600), ("min", 60)):
        if whole >= size and whole % size == 0:
            return f"{whole // size} {unit}"
    return f"{round(whole / 60)} min" if whole >= 600 else f"{whole} s"


async def _call_resume(
    impl: Any, ctx: "_NodeExecutionContext", event: ResumeEvent
) -> dict[str, list[Item]]:
    """§17.13: the node's optional `resume`. It finishes the step; suspending
    again from here is a plugin fault, not a second wait."""
    if not can_resume(impl):
        raise NodeConfigurationError("This node has no resume method to finish its callback.")
    try:
        result: dict[str, list[Item]] = await impl.resume(ctx, event)
    except StepSuspended:
        raise NodeConfigurationError(
            "This node suspended again while finishing a callback."
        ) from None
    return result


async def _call_poll(impl: Any, ctx: "_NodeExecutionContext") -> PollOutcome:
    """§17.13: one call to the node's optional `poll`."""
    if not can_poll(impl):
        raise NodeConfigurationError("This node has no poll method.")
    try:
        outcome = await impl.poll(ctx)
    except StepSuspended:
        raise NodeConfigurationError("This node suspended from inside poll.") from None
    if not isinstance(outcome, PollOutcome):
        raise NodeConfigurationError("This node's poll did not return a PollOutcome.")
    return outcome


def _node_role(node: NodeInstance, manifest: NodeManifest) -> NodeRole:
    if node.type in WAIT_NODE_TYPES:
        return "wait"
    if node.type in CREW_NODE_TYPES:
        return "crew"
    if node.type in SUBFLOW_NODE_TYPES:
        return "subflow"
    if node.type in LOOP_NODE_TYPES:
        return "loop"
    if node.type in APPROVAL_NODE_TYPES:
        return "approval"
    if manifest.kind == "ai_root":
        return "agent"
    return "standard"


def _trigger_ids(child: FlowDefinition) -> frozenset[str]:
    """The child's Sub-workflow Trigger node ids — the docs `_child_output`
    must not mistake for the body's own result."""
    return frozenset(node.id for node in child.nodes if node.type in SUBWORKFLOW_TRIGGER_TYPES)


def _returned_outcome(items: list[Any]) -> tuple[str | None, str | None]:
    """The body's own account of itself, off a Return step's `_return` envelope.

    Read from the first item that carries one — a pass has one outcome however
    many results it returns. `(None, None)` when the body ran no Return step,
    which the caller reads as "it did not say" rather than as a failure."""
    for raw in items:
        payload = raw.get("json") if isinstance(raw, dict) else None
        envelope = payload.get(RETURN_KEY) if isinstance(payload, dict) else None
        if isinstance(envelope, dict):
            status = envelope.get("status")
            message = envelope.get("message")
            return (
                str(status) if isinstance(status, str) and status else None,
                str(message) if isinstance(message, str) and message else None,
            )
    return None, None


def _child_output(docs: "list[tuple[str, Any]]", trigger_ids: "frozenset[str]") -> list[Any]:
    """What a finished child flow handed back, from its steps' output docs in
    reverse `nodes_in_order`.

    A Return step wins outright wherever it sits, because it is the body
    *saying* what it produced rather than the caller guessing. Without one this
    falls back to the old rule — the last node with a non-empty `main` — which
    is wrong for a body ending in a notification (it returns the API's reply),
    and Return fixes that case because the envelope beats position.

    The trigger is excluded from the fallback, and that is the other half. A
    body whose worker legitimately emits nothing prunes everything downstream
    of it — including any Return, which is why the node alone could not fix
    this — so the walk used to reach the trigger and hand the caller back its
    own input dressed up as output. Skipping it means "the body ran and
    produced nothing" reads as nothing. A trigger-only body still echoes,
    because there a pass-through is the only thing it could mean."""
    fallback: list[Any] = []
    trigger_items: list[Any] = []
    for node_id, doc in docs:
        if not isinstance(doc, dict):
            continue
        main = doc.get("main")
        if not main:
            continue
        if _returned_outcome(main) != (None, None):
            return list(main)
        if node_id in trigger_ids:
            if not trigger_items:
                trigger_items = list(main)
            continue
        if not fallback:
            fallback = list(main)
    if fallback:
        return fallback
    return trigger_items if len(docs) <= 1 else []


def _check_input_contract(schema: Any, items: list[Item]) -> str | None:
    """P9.2 input-schema contract: every item a parent hands a sub-workflow
    must match the child trigger's `input_schema` (JSON Schema over the
    item's `json` payload). Empty/absent schema accepts anything. Returns the
    first violation as a plain-language error, or None when the contract
    holds."""
    if isinstance(schema, str) and schema.strip():
        try:
            schema = json.loads(schema)
        except ValueError:
            return "the sub-workflow's expected-input schema is not valid JSON"
    if not isinstance(schema, dict) or not schema:
        return None
    try:
        jsonschema.Draft202012Validator.check_schema(schema)
    except jsonschema.SchemaError as error:
        return f"the sub-workflow's expected-input schema is invalid: {error.message}"
    validator = jsonschema.Draft202012Validator(schema)
    for index, item in enumerate(items):
        violation = next(iter(validator.iter_errors(item.json_)), None)
        if violation is not None:
            return (
                f"input item {index} does not match the sub-workflow's expected"
                f" input: {violation.message}"
            )
    return None


def _optional_usd(raw: Any) -> float | None:
    """CE13: a cost-cap param as dollars, or None when unset. A value that is
    not a positive number is refused rather than read as "no limit" — an
    author who typed a limit meant to have one."""
    if raw in (None, ""):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = -1.0
    if value <= 0:
        raise TamtreeRunError.of(
            "workflow.invalid_definition", f"the cost limit must be a positive amount, not {raw!r}"
        )
    return value


def _wait_seconds(node: NodeInstance) -> float:
    raw = node.params.get("seconds", 0)
    try:
        return float(raw)
    except (TypeError, ValueError) as error:
        raise ApplicationError(
            f"wait node {node.id!r} has a non-numeric 'seconds' param: {raw!r}",
            non_retryable=True,
        ) from error


def _wait_until(node: NodeInstance) -> str:
    """The Wait node's target moment as a UTC ISO-8601 string, or "" for a
    duration wait.

    Parsed here rather than in the workflow because a bad timestamp is a
    configuration error the author must see once, non-retryably — and because
    workflow code cannot be trusted with `fromisoformat`'s locale-free but
    version-sensitive edges."""
    if node.params.get("mode") != "until":
        return ""
    raw = node.params.get("until", "")
    text = str(raw).strip()
    if not text:
        raise ApplicationError(
            f"wait node {node.id!r} is set to wait until a moment but has no 'until' param",
            non_retryable=True,
        )
    try:
        target = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise ApplicationError(
            f"wait node {node.id!r} has an unreadable 'until' param: {raw!r} "
            "(expected an ISO-8601 moment, e.g. 2026-08-01T09:00:00Z)",
            non_retryable=True,
        ) from error
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)  # a naive moment is read as UTC
    return target.astimezone(UTC).isoformat()


# §17.13: a webhook Wait's wait when the author set none, and the ceiling the
# param allows (a deployment's TAMTREE_MAX_SUSPEND_S may be lower still).
WAIT_WEBHOOK_DEFAULT_S = 24 * 3600.0


def _wait_webhook(node: NodeInstance) -> tuple[bool, float, Literal["fail", "continue"]]:
    """The Wait node's "until a webhook is called" settings: whether it is in
    that mode, how long it waits, and what a timeout does. Read from the stored
    params like `seconds` and `until` — a non-number is the author's to fix,
    once, non-retryably."""
    if node.type not in WAIT_NODE_TYPES or node.params.get("mode") != "webhook":
        return False, 0.0, "fail"
    raw = node.params.get("max_wait_s", WAIT_WEBHOOK_DEFAULT_S)
    try:
        max_wait_s = float(raw)
    except (TypeError, ValueError) as error:
        raise ApplicationError(
            f"wait node {node.id!r} has a non-numeric 'max_wait_s' param: {raw!r}",
            non_retryable=True,
        ) from error
    if max_wait_s <= 0:
        raise ApplicationError(
            f"wait node {node.id!r} must wait for longer than zero seconds", non_retryable=True
        )
    on_timeout: Literal["fail", "continue"] = (
        "continue" if node.params.get("on_timeout") == "continue" else "fail"
    )
    return True, max_wait_s, on_timeout


def _reachable_webhook_waits(definition: FlowDefinition, node_id: str) -> list[NodeInstance]:
    """§17.13 `$execution.resume_url`: every webhook-mode Wait downstream of
    `node_id`, following connections forward."""
    nodes = {node.id: node for node in definition.nodes}
    onward: dict[str, list[str]] = {}
    for edge in definition.connections:
        onward.setdefault(edge.from_node, []).append(edge.to_node)
    seen: set[str] = set()
    frontier = list(onward.get(node_id, []))
    waits: list[NodeInstance] = []
    while frontier:
        current = frontier.pop()
        if current in seen or current not in nodes:
            continue
        seen.add(current)
        if _wait_webhook(nodes[current])[0]:
            waits.append(nodes[current])
        frontier.extend(onward.get(current, []))
    return sorted(waits, key=lambda wait: wait.id)


def _mentions_node(params: Mapping[str, Any]) -> bool:
    """Whether a step can read `$node(...)`. Only `ctx.param` evaluates
    expressions against `node_items`, and only over the node's own params;
    the evaluator accepts `$node` only spelled exactly so, so a step whose
    params never contain the text cannot reach another node's output."""
    return "$node" in json.dumps(params, default=str)


def _mentions_resume_url(params: Mapping[str, Any]) -> bool:
    text = json.dumps(params, default=str)
    return "$execution" in text and "resume_url" in text


def _loop_mode(node: NodeInstance) -> str:
    mode = str(node.params.get("mode") or "for_each")
    if mode not in {"for_each", "while"}:
        raise ApplicationError(
            f"loop node {node.id!r} has an unknown mode {mode!r} (expected 'for_each' or 'while')",
            non_retryable=True,
        )
    if mode == "while" and not str(node.params.get("condition") or "").strip():
        raise ApplicationError(
            f"loop node {node.id!r} repeats while a condition holds but has no condition",
            non_retryable=True,
        )
    return mode


def _loop_choice(node: NodeInstance, param: str, allowed: tuple[str, ...]) -> str:
    raw = node.params.get(param)
    value = allowed[0] if raw is None or raw == "" else str(raw)
    if value not in allowed:
        raise ApplicationError(
            f"loop node {node.id!r} has an unknown {param!r}: {raw!r}"
            f" (expected one of {', '.join(allowed)})",
            non_retryable=True,
        )
    return value


def _loop_int(node: NodeInstance, param: str, default: int, low: int, high: int) -> int:
    """A loop's numeric knob, read once at plan time and clamped into range
    (D-L7). Clamping rather than rejecting is deliberate: the bounds exist to
    keep workflow history finite, and an author who typed 10000 meant "a lot",
    not "fail my run"."""
    raw = node.params.get(param, default)
    if raw is None or raw == "":
        return default
    try:
        value = int(float(raw))
    except (TypeError, ValueError) as error:
        raise ApplicationError(
            f"loop node {node.id!r} has a non-numeric {param!r} param: {raw!r}",
            non_retryable=True,
        ) from error
    return max(low, min(high, value))


def _approval_timeout_s(node: NodeInstance) -> float:
    """How long an approval gate waits, read once at plan time. Negative is
    read as 0 — "wait forever" — rather than rejected: a negative duration has
    no other sensible reading, and failing the run over it would punish a typo
    with a dead flow."""
    raw = node.params.get("timeout_s", DEFAULT_APPROVAL_TIMEOUT_S)
    if raw is None or raw == "":
        return DEFAULT_APPROVAL_TIMEOUT_S
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError) as error:
        raise ApplicationError(
            f"approval node {node.id!r} has a non-numeric 'timeout_s' param: {raw!r}",
            non_retryable=True,
        ) from error


def _approval_on_timeout(node: NodeInstance) -> str:
    raw = node.params.get("on_timeout")
    value = "reject" if raw is None or raw == "" else str(raw)
    if value not in {"reject", "approve"}:
        raise ApplicationError(
            f"approval node {node.id!r} has an unknown 'on_timeout': {raw!r}"
            " (expected 'reject' or 'approve')",
            non_retryable=True,
        )
    return value


def _loop_batch_size(node: NodeInstance) -> int:
    return _loop_int(node, "batch_size", 1, 1, MAX_LOOP_BATCH_SIZE)


def _loop_max_iterations(node: NodeInstance) -> int:
    return _loop_int(node, "max_iterations", 25, 1, MAX_LOOP_ITERATIONS)


def _poll_batches(items: list[dict[str, Any]], fire_mode: str) -> list[list[dict[str, Any]]]:
    """Split a fire's new items into per-run batches (P12.1 TR1): one batch of
    all items in `batch` mode; one item per run in `per_item`, capped at
    `PER_ITEM_RUN_CAP` with the overflow folded into the last run so a burst
    never starts unbounded runs."""
    if fire_mode != "per_item":
        return [items]
    if len(items) <= PER_ITEM_RUN_CAP:
        return [[item] for item in items]
    batches: list[list[dict[str, Any]]] = [[item] for item in items[: PER_ITEM_RUN_CAP - 1]]
    batches.append(items[PER_ITEM_RUN_CAP - 1 :])
    return batches


def _step_error_bag(error: Exception) -> dict[str, str]:
    """What a failed step records about why, for the run page to render.

    A §6.7 expression failure gets its structure back rather than being
    flattened into one sentence: the run page has the room to show which
    parameter, the expression as the author wrote it, and the next move as
    separate things, and it can only do that if they arrive separately. Values
    are stringified because every other reader of this bag (and of
    `runs.error`) already assumes strings.

    Asked of anything with an `as_node_error()`, not of `ExpressionError` by
    name — that method is what the test was really about. A Code step's
    `CodeNodeError` reports the line its code broke on the same way, so the run
    page and the editor read it as a field instead of parsing the sentence. A
    missing value is dropped rather than written as `"None"`, as before.
    """
    reporter = getattr(error, "as_node_error", None)
    if not callable(reporter):
        bag = {"code": type(error).__name__, "message": str(error)}
        if isinstance(error, StepExecutionError):
            # 2.8.0: the other side's own code, and its word that a retry won't
            # help, kept as fields so the run page need not parse the sentence.
            if error.code:
                bag["reported_code"] = error.code
            if not error.retryable:
                bag["retryable"] = "false"
        return bag
    fields = reporter()
    return {key: str(value) for key, value in fields.items() if value is not None and str(value)}


def _authoring_run_error(error: Exception, node_id: str) -> tuple[RunError, ...]:
    """The classified `RunError` for a failure the *author* caused, as
    `ApplicationError` details — empty for anything else, which keeps the
    existing (unclassified, boundary-owned) path for every other node error
    untouched.

    Three shapes qualify, and for the same reason: all three are the flow
    saying something the platform cannot fix. An `ExpressionError` is a `{{ }}`
    that does not work out; a `NodeConfigurationError` is a node declaring
    itself unrunnable as configured — a blank required parameter, a knowledge
    base left unchosen, an empty Code step; a `StepExecutionError` is a step
    that ran on the tenant's behalf and failed on its own terms, which is what
    a `KeyError` in a Code step or a raise inside a published App is. Without a
    `RunError` here the workflow's `_run_error` finds nothing in the chain and
    falls back to `platform.unexpected`, whose sentence tells the author "this
    is not caused by your workflow configuration" about the one thing that is.

    The third is the only one that stays **retryable** — see the
    `non_retryable=` computation at the boundary, which is widened to it only
    when the node raised it with `retryable=False` (2.8.0). Blame and
    retryability are separate questions, and a step that failed on its own
    terms can still succeed on attempt two.

    A fourth shape, a `TamtreeRunError`, is a node that classified its own
    failure, and it is passed through as it was classified rather than
    second-guessed here. Its own code decides whether a retry happens: only
    `transient.*` gets one.
    """
    if isinstance(error, ExpressionError):
        return (
            RunError.of(
                "workflow.invalid_expression",
                error.headline(),
                node_id=node_id,
                field=error.field,
            ),
        )
    if isinstance(error, NodeConfigurationError):
        # The node wrote this sentence for the author (§20.2 contract: it is
        # carried verbatim), and `workflow` category is what keeps it from
        # being sanitized away on the way to the banner.
        return (RunError.of("workflow.invalid_definition", str(error), node_id=node_id),)
    if isinstance(error, StepExecutionError):
        # Same contract, different fix: the sentence is the author's to read
        # rather than to act on by editing a parameter. `run_code` writes every
        # one of these for the person who wrote the step, and a `platform`
        # banner over their own `KeyError` apologised for an outage that never
        # happened while hiding the traceback's last line.
        return (RunError.of("workflow.step_failed", str(error), node_id=node_id),)
    if isinstance(error, TamtreeRunError):
        # A node that already knows its classification: a model provider
        # refusing the step's profile (`resource.model_access_denied`, raised
        # by `tamtree_ai`'s `translating`), an Agent step's answer missing its
        # schema. Unread, it was retried as an anonymous node error and ended
        # `platform.unexpected`. `classify` keeps the code, anchors it to this
        # step, and still sanitizes a `platform`/`transient` sentence (D-E3).
        return (classify(error, node_id=node_id),)
    return ()


def _items_in(inputs: Mapping[str, Sequence[Any]]) -> int:
    """S2: how many items a step received, summed across every input port. A
    Merge reads two ports, so the count has to mean "what arrived", not "what
    arrived on main"."""
    return sum(len(items) for items in inputs.values())


def _port_counts(outputs: Mapping[str, Sequence[Any]]) -> dict[str, int]:
    """S2: the per-port item breakdown a completion carries. A port that emitted
    nothing keeps its `0` rather than being dropped — "the false branch took no
    items" and "there is no false branch" are different answers, and the run
    tree has to be able to tell them apart."""
    return {port: len(items) for port, items in outputs.items()}


def _state_snapshot(
    dispatched: Mapping[str, Any], updates: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """§6.7: the run's `$vars` as of the **end of this step**, capped for storage.

    `dispatched` is what the step was handed (`inp.variables`, fixed when the
    activity was dispatched) and `updates` is what it wrote. Their union is the
    state the *next* step will see, which is the same thing as the state at the
    end of this one — so one expression serves both the succeeded and the failed
    write, with the failed one simply passing no updates. That is not a
    shortcut: D-V4 makes "a failed node writes nothing" true by construction, so
    a failure's snapshot *is* what it was dispatched with, and recording it is
    what lets a reader answer "what was `$vars` when it broke" (architect §3.2).

    Capped here rather than at each call site so no write path can forget it.
    """
    return capped_variables({**dispatched, **(updates or {})})


def _step_complete_event(
    run_id: str,
    step_id: str,
    status: str,
    duration_ms: int,
    *,
    output_ref: str | None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: float = 0.0,
    step_path: str | None = None,
    iteration: int | None = None,
    items_in: int | None = None,
    items_out: int | None = None,
    ports: dict[str, int] | None = None,
    variables: dict[str, Any] | None = None,
    error_line: int | None = None,
    code_hash: str | None = None,
    dry_run: bool | None = None,
) -> StepCompleteEvent:
    return StepCompleteEvent(
        run_id=run_id,
        seq=0,  # stamped by the publisher (§6.10)
        ts=datetime.now(UTC),
        step_id=step_id,
        status=status,
        duration_ms=duration_ms,
        output_ref=output_ref,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        # S1: the identity `step_start` already carried. `node_id` repeats
        # `step_id` deliberately — it is named separately so a consumer reads
        # the same pair of fields on both events rather than one field on one
        # and two on the other.
        node_id=step_id,
        iteration=iteration,
        # A top-level step's path *is* its node id; only nesting makes the two
        # differ, and only the callers inside nesting pass it.
        step_path=step_path if step_path is not None else step_id,
        items_in=items_in,
        items_out=items_out,
        ports=ports,
        variables=variables,
        error_line=error_line,
        code_hash=code_hash,
        dry_run=dry_run,
    )


def _bag_line(bag: Mapping[str, str]) -> int | None:
    """The step bag's `line`, back as the int the wire carries — `None` when
    absent or not a number (the bag is stringified, `_step_error_bag`)."""
    raw = bag.get("line")
    return int(raw) if raw is not None and raw.isdigit() else None


class _ListedPrice(NamedTuple):
    """A `model_pricing` row as the ladder needs it: the rates, and what the row
    *is* (T16). Carried together because reading the rates without the source is
    exactly how a refreshed catalog estimate would come to be labelled exact."""

    rates: PriceRow
    source: CostSource


class _StepUsage:
    """P4.9: one step's usage as `_execute_step` prices it — the summed
    `report_usage` records with the (last) provider/model that priced them.

    T7: `cost_usd` is the sum over *records*, not one price applied to a token
    total, and it is `None` when nothing in the step could be priced at all.
    `cost_source` is the weakest rung any record landed on, so a step that
    priced four calls exactly and one not at all is never presented as exact."""

    __slots__ = ("cost_source", "cost_usd", "model", "provider", "tokens_in", "tokens_out")

    def __init__(self) -> None:
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost_usd: Decimal | None = None
        self.cost_source: CostSource | None = None
        self.provider = ""
        self.model = ""


class PipelineActivities:
    """Class-based activities receiving the boot-time RuntimeContext (§6.5)."""

    def __init__(
        self, ctx: RuntimeContext, *, digest_signaller: DigestSignaller | None = None
    ) -> None:
        self._ctx = ctx
        # Digest: what `ctx.digests` signals a key's workflow through. None on a
        # worker that cannot reach Temporal (the CLI local runner): the item is
        # still stored, and the sweep is what would signal it.
        self._digest_signaller = digest_signaller

    # -- seams ------------------------------------------------------------

    def _store(self) -> ObjectStore:
        if self._ctx.object_store is None:
            raise worker_misconfigured("an object store")
        return self._ctx.object_store

    @activity.defn
    @run_error_boundary
    async def sweep_orphan_binaries(self, inp: BinaryGcInput) -> BinaryGcResult:
        """P14 T9.2: reclaim run-orphan `ws/{ws}/binary/{id}` scratch across all
        workspaces (a maintenance context, so the raw store — not a
        `WorkspaceObjectStore`). TTL-based, never reference-traced: see
        `gc_orphan_objects` in `stores.py` for why the TTL alone is safe.

        AD1.1: the same pass drops asset bytes whose row is gone, and (AD2.3)
        run-scoped scratch of runs finished more than the TTL ago, both checked
        against the DB per workspace. A worker with no DB handle skips those."""
        asset_db = self._ctx.asset_db
        counts = await gc_orphan_objects(
            self._store(),
            now=datetime.now(UTC),
            ttl=timedelta(days=inp.ttl_days),
            max_deletes=inp.max_deletes,
            live_asset_keys=(
                functools.partial(live_asset_keys, asset_db) if asset_db is not None else None
            ),
            finished_run_ids=(
                functools.partial(finished_run_ids, asset_db) if asset_db is not None else None
            ),
        )
        return BinaryGcResult(
            deleted=counts.binaries,
            assets_deleted=counts.assets,
            run_binaries_deleted=counts.run_binaries,
        )

    @activity.defn
    @run_error_boundary
    async def purge_asset_trash(self, inp: AssetTrashPurgeInput) -> AssetTrashPurgeResult:
        """AD3.4 + AD4.2: move stale run outputs to the trash where a workspace
        has retention on, then delete what has been in the trash past the
        window — rows first, then bytes. A worker with no DB handle has no
        library and reports zero."""
        if self._ctx.asset_db is None:
            return AssetTrashPurgeResult()
        sweep = await sweep_asset_trash(
            self._ctx.asset_db,
            self._store(),
            now=datetime.now(UTC),
            trash_window=timedelta(days=inp.trash_days),
            max_per_workspace=inp.max_per_workspace,
        )
        return AssetTrashPurgeResult(trashed=sweep.trashed, purged=sweep.purged)

    @activity.defn
    @run_error_boundary
    async def sweep_expired_assets(self, inp: AssetExpiryInput) -> AssetExpiryResult:
        """H1: move live assets past their `expires_at` to the trash. A worker
        with no DB handle has no library and reports zero."""
        if self._ctx.asset_db is None:
            return AssetExpiryResult()
        expired = await expire_assets(
            self._ctx.asset_db,
            now=datetime.now(UTC),
            max_per_workspace=inp.max_per_workspace,
        )
        return AssetExpiryResult(expired=expired)

    @activity.defn
    @run_error_boundary
    async def purge_expired_traces(self, inp: TraceRetentionInput) -> TraceRetentionResult:
        """OB-T1: drop `run_events` rows (and the LLM payloads they reference)
        past each workspace's `trace_retention_days` window. A worker booted
        without the trace seam — the CLI local runner, the kernel smoke — has
        nothing to sweep and reports zero rather than failing the schedule."""
        now = datetime.now(UTC)
        deleted = 0
        if self._ctx.traces is not None:
            deleted = await self._ctx.traces.purge_expired_events(
                now=now, max_deletes_per_workspace=inp.max_deletes_per_workspace
            )
        # D-E7: the same daily tick expires `error_reports`. Their window is a
        # deployment setting, not a per-workspace one — they are operator data
        # about our failures, and a tenant has no say over how long we keep a
        # traceback of our own bug.
        reports = 0
        if self._ctx.errors is not None:
            reports = await self._ctx.errors.purge_expired(
                now=now, retention_days=self._ctx.settings.error_report_retention_days
            )
        return TraceRetentionResult(deleted=deleted, error_reports_deleted=reports)

    @activity.defn
    @run_error_boundary
    async def sweep_resume_tokens(self, inp: ResumeTokenSweepInput) -> ResumeTokenSweepResult:
        """cloud-functions F2: revoke `prepared` resume tokens whose activity
        died (§5.2's backstop) and prune rows past retention with their
        callback bodies (§5.4). A worker booted without the token seam has
        minted none and reports zero.

        Rows go before objects, so a failed body delete leaves an orphaned
        object, never a row pointing at absent bytes."""
        tokens = self._ctx.resume_tokens
        if tokens is None:
            return ResumeTokenSweepResult()
        now = datetime.now(UTC)
        revoked, deleted, refs = await tokens.sweep(
            prepared_before=now - timedelta(seconds=inp.prepared_ttl_s),
            expired_before=now - timedelta(days=inp.retention_days),
            limit_per_workspace=inp.max_per_workspace,
        )
        bodies = 0
        if self._ctx.object_store is not None:
            for ref in refs:
                try:
                    await self._ctx.object_store.delete(ref)
                except Exception as exc:  # never fail the sweep over one body
                    activity.logger.warning("resume sweep: could not delete %s: %s", ref, exc)
                    continue
                bodies += 1
        return ResumeTokenSweepResult(revoked=revoked, deleted=deleted, bodies_deleted=bodies)

    @activity.defn
    @run_error_boundary
    async def ensure_partitions(self, inp: PartitionMaintenanceInput) -> PartitionMaintenanceResult:
        """OB2-T6 (§10.4): create the monthly partitions the append-heavy
        tables are missing, so no insert ever meets "no partition of relation
        ... found for row". A worker booted without the seam — the CLI local
        runner, the kernel smoke — has no database to maintain and reports
        zero, exactly like the retention sweep above."""
        if self._ctx.partitions is None:
            return PartitionMaintenanceResult(created=0)
        created = await self._ctx.partitions.ensure_partitions(
            now=datetime.now(UTC), months_ahead=inp.months_ahead
        )
        # R5: the same daily tick checks the budget gate's month-to-date totals
        # against the ledger they summarise, and corrects any that drifted.
        corrected = await self._ctx.partitions.reconcile_usage_month_totals()
        if corrected:
            activity.logger.warning(
                "corrected %d month-to-date spend totals from the ledger", corrected
            )
        # R13: and the listings' daily run rollup over yesterday and today.
        days_corrected = await self._ctx.partitions.reconcile_flow_run_days(days=2)
        if days_corrected:
            activity.logger.warning(
                "corrected %d flow run-day rollup rows from runs", days_corrected
            )
        # And expired idempotency keys, which reads already ignore: each holds
        # a stored tool result, and nothing else ever deletes them.
        keys_deleted = await self._ctx.partitions.sweep_idempotency_keys(
            max_rows=IDEMPOTENCY_SWEEP_BATCH
        )
        return PartitionMaintenanceResult(
            created=created,
            month_totals_corrected=corrected,
            flow_run_days_corrected=days_corrected,
            idempotency_keys_deleted=keys_deleted,
        )

    @activity.defn
    @run_error_boundary
    async def reconcile_search_index(self, inp: SearchReconcileInput) -> SearchReconcileResult:
        """search-box S1: insert `search_documents` rows a trigger never wrote
        and delete rows whose entity is gone, in every workspace. A worker
        booted without the seam has no index to repair and reports zero. A
        non-zero count is logged: it means some write path missed a trigger."""
        if self._ctx.search_index is None:
            return SearchReconcileResult()
        workspaces, inserted, deleted = await self._ctx.search_index.reconcile_all()
        if inserted or deleted:
            activity.logger.warning(
                "search reconcile fixed %d missing and %d orphaned rows", inserted, deleted
            )
        return SearchReconcileResult(workspaces=workspaces, inserted=inserted, deleted=deleted)

    def _flows(self) -> FlowProvider:
        if self._ctx.flows is None:
            raise worker_misconfigured("a flow provider")
        return self._ctx.flows

    async def _manifests(self, workspace_id: str) -> dict[str, NodeManifest]:
        """The node catalog this workspace sees: the registry, plus its own
        declarative nodes (H6).

        Workspace-scoped because half of it is tenant data — which is also why
        this is `async` and takes an id, where it used to be a plain registry
        read. **Code wins a name clash** (D-G5): `setdefault` leaves an installed
        implementation in place, so a plugin installed after a row was written
        takes precedence rather than the row shadowing it."""
        manifests = {name: impl.manifest for name, impl in self._ctx.registry.nodes().items()}
        if self._ctx.declarative_nodes is None:
            return manifests
        for name, raw in (await self._ctx.declarative_nodes.node_manifests(workspace_id)).items():
            manifests.setdefault(name, NodeManifest.model_validate(raw))
        return manifests

    def _node_impl(self, node_type: str, manifest: NodeManifest) -> Any:
        """The implementation for one step, across both tiers.

        Registry first, then the declarative overlay — the same order and the
        same precedence as every other resolution point (D-G5). The declarative
        answer is an adapter satisfying the node's own `execute` shape, so
        everything downstream of here — the guardrail in-pass, the step record,
        the usage ledger, the error envelope — is unchanged and unaware."""
        impl = self._ctx.registry.nodes().get(node_type)
        if impl is not None:
            return impl
        if manifest.tier == "declarative" and self._ctx.declarative_nodes is not None:
            return _DeclarativeNode(self._ctx.declarative_nodes, manifest)
        return None

    @staticmethod
    def _step_id(run: RunInput, node_id: str) -> str:
        """P4.10 nesting: a nested run shares the parent's `run_id`, so its
        object-store keys and `run_steps` rows are namespaced by the run's
        `step_prefix` to keep them from colliding with the parent's (and each
        other's). Empty prefix → the raw node id, so top-level runs and every
        existing key shape are unchanged."""
        return run.step_prefix + node_id

    def _output_key(self, run: RunInput, node_id: str) -> str:
        return step_output_key(run.workspace_id, run.run_id, self._step_id(run, node_id))

    def _digest_handle(self, run: RunInput, node_id: str) -> DigestHandle | None:
        if self._ctx.digests is None:
            return None
        return DigestHandle(
            store=self._ctx.digests,
            signal=self._digest_signaller,
            workspace_id=run.workspace_id,
            # One ref per (run, step, item): a loop pass or nested call has its
            # own `step_prefix`, so its adds are distinct from the parent's.
            source_prefix=f"{run.run_id}:{self._step_id(run, node_id)}:",
        )

    def _credential_provider(self) -> CredentialProvider | None:
        providers = self._ctx.registry.credential_providers()
        return providers.get("envelope")

    def _asset_store(self, ws_store: WorkspaceObjectStore, run: RunInput) -> AssetStore | None:
        """Bind the Asset Library seam to this run: a `DbAssetStore` over the
        worker's DB handle (engine role, INSERT+SELECT) that sets the RLS
        `app.workspace_id` on every transaction and stamps `Save Asset` rows
        with `created_by_run_id`. When the worker booted without a DB handle
        (the CLI local runner / goldens), fall back to the pre-bound in-memory
        store so `Save/Load/List Asset` still run; only when neither is present
        does `ctx.assets` fail loudly."""
        if self._ctx.asset_db is not None:
            return DbAssetStore(
                connect=self._ctx.asset_db,
                object_store=ws_store,
                workspace_id=run.workspace_id,
                run_id=run.run_id,
            )
        return self._ctx.asset_store

    async def _definition(self, run: RunInput) -> FlowDefinition:
        """The run's definition, with a test case's step overrides laid over
        it (flow-test-management R2). Only runs that carry an options doc can
        have overrides, so a triggered run never reads one."""
        definition = await self._base_definition(run)
        if run.nested or (run.flow_version != 0 and not run.simulate):
            return definition
        options = await self._run_options(run)
        if not options.overrides:
            return definition
        return apply_step_overrides(definition, options.overrides)

    async def _base_definition(self, run: RunInput) -> FlowDefinition:
        if run.flow_version == 0:
            # Editor test-run (§6.2): the draft definition was snapshotted
            # into the object store (the run's input_ref) at run creation,
            # so the run replays exactly what was tested — never the live,
            # still-mutable draft row.
            data = await self._store().get_json(draft_definition_key(run.workspace_id, run.run_id))
            if data is None:
                raise ApplicationError(
                    f"draft run {run.run_id} has no definition snapshot", non_retryable=True
                )
            return FlowDefinition.model_validate(data)
        return await self._flows().load(run.workspace_id, run.flow_id, run.flow_version)

    async def _record_step(self, record: StepRecord) -> None:
        captured = _EPHEMERAL_RECORDS.get()
        if captured is not None:
            captured.append(record)
            return
        if self._ctx.runs is not None:
            await self._ctx.runs.record_step(record.model_copy(update={"attempt": _attempt()}))

    async def _budget_exceeded(self, workspace_id: str) -> bool:
        """P4.9 kill-switch check at the step boundary — piggybacks on the
        step activity so the workflow never needs an extra activity call."""
        if self._ctx.runs is None:
            return False
        return await self._ctx.runs.budget_exceeded(workspace_id)

    async def _audit_budget_kill(self, inp: FinalizeRunInput) -> None:
        """SEC-H1: a budget kill-switch trip is a security-relevant event —
        record it through the §17.7 audit sink. Workers booted without hooks
        (bare test registries) skip the entry rather than failing the
        finalize activity."""
        try:
            sink = self._ctx.registry.audit_sink()
        except KeyError:
            return
        await sink.record(
            AuditEntry(
                workspace_id=inp.run.workspace_id,
                principal="system:engine",
                action="budget.kill_switch",
                resource_type="run",
                resource_id=inp.run.run_id,
                detail={"flow_id": inp.run.flow_id, "flow_version": inp.run.flow_version},
            )
        )

    async def _price_usage(self, records: list[dict[str, Any]]) -> "_StepUsage":
        """Price the step's `report_usage` records **one by one** and sum the
        results (T7), through `resolve_cost`'s ladder (§10.2).

        This used to sum the tokens first and price the total once against a
        single `(provider, model)` pair. Two things broke that:

        - **A billed cost is per call and cannot be multiplied.** It is what the
          provider charged for one request, discounts already applied; there is
          no rate in it to scale.
        - **A step is not one model.** A failover route can legitimately land on
          two providers inside one step, and an agent loop takes several turns.
          Pricing the token total against whichever `(provider, model)` happened
          to be reported last charged every turn at the last turn's rate.

        The step's `cost_source` is therefore the **weakest** rung any record
        landed on, and `cost_usd` is `None` only when *nothing* in the step
        could be priced — a partially-priced step reports what it does know,
        labelled `unpriced` so nobody reads it as the whole bill.
        """
        usage = _StepUsage()
        listed_by_model: dict[tuple[str, str], _ListedPrice | None] = {}
        costs: list[Decimal] = []
        sources: list[CostSource] = []
        for record in records:
            tokens_in, tokens_out = int(record["tokens_in"]), int(record["tokens_out"])
            billed = record.get("cost_usd")
            usage.tokens_in += tokens_in
            usage.tokens_out += tokens_out
            provider = str(record["provider"] or "")
            model = str(record["model"] or "")
            usage.provider = provider or usage.provider
            usage.model = model or usage.model
            # Every record is a call the node made, so every record is priced —
            # including one with no tokens and no billed figure. That shape is
            # what a speech, video or image generation reports when the
            # provider's price lookup has not answered, and it used to be
            # skipped here as "no spend": no ledger row, no `unpriced` label,
            # and `free` on the run (`changes/2026-09-25-metered-spend-contract`).
            # `resolve_cost` prices it `unpriced`, or `free` for a local provider.
            key = (provider, model)
            if key not in listed_by_model:
                # One price-book read per distinct model, not per record: an
                # agent loop reports a record per turn and they are all the
                # same model.
                listed_by_model[key] = await self._listed_price(provider, model)
            row = listed_by_model[key]
            cost, source = resolve_cost(
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                provider=provider,
                model=model,
                billed_usd=billed if isinstance(billed, Decimal) else None,
                listed=None if row is None else row.rates,
                # T16: a refreshed catalog rate lives in the same table as an
                # operator's own, and must not be promoted to `listed` by
                # having been found there.
                listed_source="listed" if row is None else row.source,
            )
            sources.append(source)
            if cost is not None:
                costs.append(cost)
        if sources:
            usage.cost_source = weakest_source(sources)
            usage.cost_usd = sum(costs, Decimal(0)) if costs else None
        return usage

    async def _listed_price(self, provider: str, model: str) -> "_ListedPrice | None":
        """The workspace's `model_pricing` row, or None when there is no models
        seam at all — the ladder then falls through to `free`/`catalog`, which
        is a better answer than the zero this used to produce.

        `source` defaults to `listed` when the seam does not report one: a
        models seam written before T16 only ever served rates a person typed."""
        if self._ctx.models is None:
            return None
        row = await self._ctx.models.resolve_pricing(provider, model)
        if row is None:
            return None
        source = row.get("source")
        return _ListedPrice(
            rates={
                "input_per_1k": row["input_per_1k"],
                "output_per_1k": row["output_per_1k"],
            },
            source="catalog" if source == "catalog" else "listed",
        )

    async def _publish(self, event: "RunEvent", *, workspace_id: str) -> None:
        """§6.10 delivery split: token deltas ride the best-effort channel,
        every other event the replayable lifecycle stream (seq stamped by
        the publisher). `workspace_id` is the run's: the persisting sink
        (OB-T1) writes an RLS-scoped row and cannot derive it from the event,
        which carries only `run_id`."""
        if self._ctx.events is None or _EPHEMERAL_RECORDS.get() is not None:
            return
        if isinstance(event, TokenEvent):
            await self._ctx.events.publish_token(event)
        else:
            await self._ctx.events.publish(event, workspace_id=workspace_id)

    def _run_publisher(self, run: "RunInput") -> Callable[["RunEvent"], Awaitable[None]]:
        """`_publish` with the run's workspace already bound, for the seams
        that take a bare publish callable (the step guard, the node context)."""

        async def publish(event: "RunEvent") -> None:
            await self._publish(event, workspace_id=run.workspace_id)

        return publish

    # -- §6.5 catalog -------------------------------------------------------

    async def _run_options(self, run: RunInput) -> RunOptions:
        """The run's options doc (P3.4 partial execution, Step Workbench 1.1
        to 1.5). Only draft runs and eval case runs (`simulate`) carry one —
        triggers always run the whole flow. A missing or unreadable doc is a
        whole-flow run. A nested child shares its parent's run id, so it never
        reads the parent's doc as its own."""
        if run.nested or (run.flow_version != 0 and not run.simulate):
            return RunOptions()
        doc = await self._store().get_json(run_options_key(run.workspace_id, run.run_id))
        if not isinstance(doc, dict):
            return RunOptions()
        return RunOptions.model_validate(doc)

    async def _recorded_outputs(
        self, run: RunInput, source_run_id: str, node_ids: Iterable[str]
    ) -> dict[str, dict[str, list[dict[str, object]]]]:
        """Step Workbench 1.3: every step's recorded output doc in a past run,
        exactly as stored — every port intact, so a step after an If's `false`
        branch or a Switch case is fed by the branch that actually fired."""
        recorded: dict[str, dict[str, list[dict[str, object]]]] = {}
        for node_id in node_ids:
            doc = await self._store().get_json(
                step_output_key(run.workspace_id, source_run_id, node_id)
            )
            if isinstance(doc, dict) and any(isinstance(v, list) for v in doc.values()):
                recorded[node_id] = {
                    port: list(items) for port, items in doc.items() if isinstance(items, list)
                }
        return recorded

    async def _precomplete_pinned(
        self,
        run: RunInput,
        definition: FlowDefinition,
        node: NodeInstance,
        doc: dict[str, list[dict[str, object]]] | None = None,
        *,
        source: Literal["recorded", "case", "pinned"] = "pinned",
        source_run_id: str | None = None,
        stale: bool = False,
    ) -> StepResult:
        """Persist one node's known output as its output doc and hand back the
        pre-completed StepResult (P3.4): downstream input loading and `$node()`
        reads find the doc exactly as if the node had run.

        `doc` (Step Workbench 1.1) is the output by port, from a test case's
        mock or a past run's record, written as given. Without it the node's
        pin is used: a pin has no port, so it lands on `main`, and on `true`
        too for an If (the happy path a replay or run-from wants)."""
        if doc is None:
            serialized = [
                item.model_dump(mode="json", by_alias=True)
                for item in definition.pinned_data[node.id]
            ]
            doc = pin_output_doc(node.type, serialized)
        ref = self._output_key(run, node.id)
        # A pinned If writes one set of items onto two port keys (`true`
        # aliased to `main`); count them once.
        aliased = node.type == "tamtree.if" and "main" in doc and "true" in doc
        items_out = len(doc["main"]) if aliased else sum(len(v) for v in doc.values())
        await self._store().put_json(ref, doc)
        # S2: a pinned node emits its pinned items without ever receiving any —
        # `items_in` stays unset rather than `0`, because "nothing arrived" and
        # "this step was never fed" are different things and the tree says so.
        # `items_out` is the pinned item count, not `sum(ports)`: a pinned If
        # writes one set of items onto two port keys (`true` aliased to `main`,
        # above) so that edges resolve, and counting that as double the items
        # would be an artefact of the alias rather than anything that happened.
        ports = _port_counts(doc)
        await self._record_step(
            StepRecord(
                run_id=run.run_id,
                workspace_id=run.workspace_id,
                node_id=self._step_id(run, node.id),
                node_type=node.type,
                step_index=definition.nodes_in_order.index(node.id),
                status="succeeded",
                output_ref=ref,
                duration_ms=0,
                items_out=items_out,
                ports=ports,
                output_preview=capped_output_preview(doc),
                # Its zero cost means "not re-run", not "free": whatever these
                # items cost was paid by the run they were pinned from.
                origin="pinned",
                # resume-plan R6: which stand-in, from which run, and whether
                # it was reused although the step or its input had changed.
                source=source,
                source_run_id=source_run_id if source == "recorded" else None,
                stale=stale,
            )
        )
        await self._publish(
            _step_complete_event(
                run.run_id,
                node.id,
                "succeeded",
                0,
                output_ref=ref,
                step_path=self._step_id(run, node.id),
                items_out=items_out,
                ports=ports,
            ),
            workspace_id=run.workspace_id,
        )
        return StepResult(
            step_id=node.id,
            status="succeeded",
            output_ref=ref,
            items_count=items_out,
            emitted_ports=[port for port, port_items in doc.items() if port_items],
        )

    @activity.defn
    @run_error_boundary(hint="flow_definition")
    async def load_execution_plan(self, run: RunInput) -> WorkflowPlan:
        """Load + validate the flow snapshot, compute the plan (§6.5).

        P3.4: pinned nodes never execute — their draft-stored outputs are
        persisted here and returned as pre-completed StepResults. A run with
        a start node (partial execution) narrows the plan to that node and
        its downstream; every boundary source must be pinned. The explicit
        start node always executes, pin or not — that is what was asked for.

        The run goes `queued -> running` *first*, before anything here can
        fail. §6.2 has no `queued -> failed` edge, so a plan that refused (an
        unpublished child flow, a broken definition) used to leave the row
        `queued`: `finalize_run` hit an illegal transition, the workflow failed
        on top of the real error, and the run sat queued forever.
        """
        if self._ctx.runs is not None:  # queued -> running; a retry is a no-op
            await self._ctx.runs.transition_run(run.workspace_id, run.run_id, "running")
        definition = await self._definition(run)
        manifests = await self._manifests(run.workspace_id)
        plan = ExecutionPlan(definition, manifests)  # validates per §17.10
        options = await self._run_options(run)
        start_node_id = options.start_node_id
        scope = options.resolved_scope
        if start_node_id is not None and all(node.id != start_node_id for node in definition.nodes):
            raise TamtreeRunError.of(
                "workflow.invalid_definition",
                f"start node {start_node_id!r} is not in the flow",
                node_id=start_node_id,
            )
        # Step Workbench 1.3: a past run's recorded outputs stand in for every
        # step the scope does not run. Probed for every step but the start, so
        # the planner can stop its upstream walk at a recorded step.
        recorded: dict[str, dict[str, list[dict[str, object]]]] = {}
        if options.source_run_id and scope != "flow":
            # A step chosen to run again (resume-plan R4) needs no recording.
            rerun = set(options.rerun)
            recorded = await self._recorded_outputs(
                run,
                options.source_run_id,
                [
                    node.id
                    for node in definition.nodes
                    if node.id != start_node_id and node.id not in rerun
                ],
            )
        mocks = {
            node_id: mock
            for node_id, mock in options.mocks.items()
            if any(node.id == node_id for node in definition.nodes)
        }
        # One planner for the engine and the studio's run-plan preflight
        # (`scoped_plan`): the start step always runs; a mock, then a pin,
        # then a recorded output stand in for the rest; upstream steps with
        # none of those run first rather than refusing the run. On a
        # whole-flow run a trigger's pin is the run's *input*, not a faked
        # output — the editor sends the same bytes as the request's `input`,
        # the path the API, the CLI, the webhook ingress and the poller use —
        # so it runs, passing that input through.
        scoped = scoped_plan(
            definition,
            manifests,
            scope=scope,
            start_node_id=start_node_id,
            mocked=mocks,
            recorded=recorded,
            rerun=options.rerun,
            stop_before=options.stop_before,
        )

        def _known_doc(node_id: str) -> dict[str, list[dict[str, object]]] | None:
            source = scoped.sources[node_id]
            if source == "mocked":
                mock = mocks[node_id]
                return {mock.port: list(mock.items)}
            if source == "recorded":
                return recorded[node_id]
            return None  # pinned: `_precomplete_pinned` reads the pin

        # Precomplete every known step (not only the partial-run boundary).
        # Downstream expressions use `$node('…')` against recorded outputs; a
        # replay that only materializes the cut-set leaves farther ancestors
        # unknown and breaks prompts like `$node('proposal')`.
        precompleted_ids = set(scoped.precompleted())
        precompleted = [
            await self._precomplete_pinned(
                run,
                definition,
                node,
                _known_doc(node.id),
                source=_STAND_IN[scoped.sources[node.id]],
                source_run_id=options.source_run_id,
                stale=node.id in options.stale,
            )
            for node in plan.nodes_in_order
            if node.id in precompleted_ids
        ]
        nodes = [
            await self._plan_node(run, node, manifests[node.type])
            for node in plan.nodes_in_order
            if node.id in scoped.executes
        ]
        edges = [
            PlanEdge(
                from_node=edge.from_node,
                from_port=edge.from_port,
                to_node=edge.to_node,
                to_port=edge.to_port,
            )
            for edge in data_edges(definition, manifests)
        ]
        return WorkflowPlan(
            task_queue=TQ_DEFAULT,
            nodes=nodes,
            edges=edges,
            precompleted=precompleted,
            error_flow_id=definition.settings.error_flow_id,
            dev_mode=self._ctx.settings.dev_mode,  # DP-C/C7: debugger-friendly timeouts
            # §6.7 `$vars`: starting values, so the workflow seeds its state
            # without loading the definition a second time. A variable declared
            # without a default starts as None, which is what an unwritten
            # variable reads as anyway.
            # Step Workbench 1.3: a fixture's variables, or a past run's
            # snapshot before the scope's start, overlay the defaults.
            variable_defaults={
                **{spec.name: spec.default for spec in definition.variables},
                **options.variables,
            },
            callbacks=await self._has_callback(run),
        )

    async def _has_callback(self, run: RunInput) -> bool:
        """Engine API E1: whether this run's edges are delivered anywhere. A
        nested run shares its parent's row and never delivers on its own."""
        if run.nested or self._ctx.callbacks is None or self._ctx.deliverer is None:
            return False
        return await self._ctx.callbacks.has_callback(run.workspace_id, run.flow_id)

    async def _resolve_child_flow(
        self, run: RunInput, node: NodeInstance, param: str, what: str, kind: str
    ) -> tuple[str, PublishedFlow]:
        """The published version a Crew / Sub-workflow / Loop step will run.

        Both refusals are the *tenant's* to fix, so they are raised classified
        (`workflow.invalid_definition`, `resource.flow_unpublished`) and anchored
        to the step. A bare `ApplicationError` here read as `platform.unexpected`:
        the author got "an internal error occurred" instead of "publish the
        child", and the workflow failed as though the fault were ours."""
        ref = node.params.get(param)
        if not ref:
            raise TamtreeRunError.of(
                "workflow.invalid_definition",
                f"{what} {node.id!r} has no {param} param — pick the flow it runs",
                node_id=node.id,
                field=param,
            )
        published = await self._flows().resolve_published(run.workspace_id, str(ref))
        if published is None:
            raise TamtreeRunError.of(
                "resource.flow_unpublished",
                f"{what} {node.id!r} runs {kind} {ref!r}, which has no published"
                " version — open it and publish it, then run this flow again. A"
                " template installs its sub-flows as drafts, so a freshly installed"
                " template needs each one published once",
                node_id=node.id,
                field=param,
            )
        return str(ref), published

    async def _plan_node(
        self, run: RunInput, node: NodeInstance, manifest: NodeManifest
    ) -> PlanNode:
        """One `PlanNode` for the workflow (§6.3). A crew-as-node (P4.10b)
        resolves its referenced crew flow to the currently published version
        and its §6.11 queue here, so the workflow starts the child
        `CrewWorkflow` from history alone — no further activity round-trip."""
        role = _node_role(node, manifest)
        # A crew lead only runs through the harness (`CrewWorkflow`), never as a
        # pipeline activity — dispatching one here dies in `AgentNode.execute`
        # with a generic error the step envelope treats as retryable, burning the
        # whole budget on a defect that can never succeed. Refuse at plan time
        # (the first activity of the run): one attempt, one plain-language error,
        # zero step records. Keyed on node *type* (the crew-lead policy), not on
        # `kind == "ai_root"` — LLM Chat/Classify/Extract/Embed and the Agent step
        # are all `ai_root` and stay legal in a pipeline.
        if role == "agent" and node.type in DEFAULT_CREW_LEAD_TYPES:
            raise TamtreeRunError.of(
                "workflow.invalid_definition",
                f"step {node.id!r} is a crew lead Agent, which only runs inside a crew"
                " workflow. In a pipeline, use the Agent step node for a single agent"
                " call, or the Crew step to run a whole crew.",
                node_id=node.id,
            )
        crew_flow_id = crew_flow_version = crew_task_queue = None
        crew_max_cost_usd: float | None = None
        crew_output_schema: dict[str, Any] | None = None
        subflow_flow_id = subflow_flow_version = subflow_task_queue = None
        loop_flow_id = loop_flow_version = loop_task_queue = None
        if role == "crew":
            crew_flow_id, published = await self._resolve_child_flow(
                run, node, "crew_flow_id", "crew node", "crew flow"
            )
            crew_flow_version = published.version
            crew_task_queue = published.task_queue
            crew_max_cost_usd = _optional_usd(node.params.get("max_cost_usd"))
            crew_output_schema = output_schema(node.params.get("output_schema"))
        if role == "subflow":
            subflow_flow_id, published = await self._resolve_child_flow(
                run, node, "flow_id", "sub-workflow node", "flow"
            )
            subflow_flow_version = published.version
            subflow_task_queue = published.task_queue
        if role == "loop":
            loop_flow_id, published = await self._resolve_child_flow(
                run, node, "flow_id", "loop node", "flow"
            )
            loop_flow_version = published.version
            loop_task_queue = published.task_queue
        webhook, webhook_max_s, webhook_on_timeout = _wait_webhook(node)
        return PlanNode(
            id=node.id,
            type=node.type,
            role=role,
            wait_seconds=_wait_seconds(node) if node.type in WAIT_NODE_TYPES else 0.0,
            wait_until=_wait_until(node) if node.type in WAIT_NODE_TYPES else "",
            wait_webhook=webhook,
            wait_max_s=webhook_max_s,
            wait_on_timeout=webhook_on_timeout,
            # L1: clamped here, in the activity, so the workflow schedules from
            # history alone. Save refuses a larger value; this catches a flow
            # stored before the ceiling existed, or one lowered since.
            timeout_s=(
                min(node.settings.timeout_s, self._ctx.settings.max_step_timeout_s)
                if node.settings.timeout_s
                else None
            ),
            retry_on_fail=node.settings.retry_on_fail,
            max_retries=node.settings.max_retries,
            on_error=node.settings.on_error,
            crew_flow_id=crew_flow_id,
            crew_flow_version=crew_flow_version,
            crew_task_queue=crew_task_queue,
            crew_max_cost_usd=crew_max_cost_usd,
            crew_output_schema=crew_output_schema,
            subflow_flow_id=subflow_flow_id,
            subflow_flow_version=subflow_flow_version,
            subflow_task_queue=subflow_task_queue,
            loop_flow_id=loop_flow_id,
            loop_flow_version=loop_flow_version,
            loop_task_queue=loop_task_queue,
            loop_mode=_loop_mode(node) if role == "loop" else "for_each",
            loop_condition=str(node.params.get("condition") or "") if role == "loop" else "",
            loop_batch_size=_loop_batch_size(node) if role == "loop" else 1,
            loop_max_iterations=_loop_max_iterations(node) if role == "loop" else 25,
            loop_on_max_iterations=(
                _loop_choice(node, "on_max_iterations", ("fail", "continue"))
                if role == "loop"
                else "fail"
            ),
            loop_on_item_error=(
                _loop_choice(node, "on_item_error", ("stop", "skip")) if role == "loop" else "stop"
            ),
            approval_timeout_s=(
                _approval_timeout_s(node) if role == "approval" else DEFAULT_APPROVAL_TIMEOUT_S
            ),
            approval_on_timeout=_approval_on_timeout(node) if role == "approval" else "reject",
        )

    @activity.defn
    @run_error_boundary
    async def run_node(self, inp: NodeStepInput) -> StepResult:
        """Execute one standard/declarative/code node (§6.5)."""
        return await self._execute_step(inp)

    @activity.defn
    @run_error_boundary
    async def run_agent_step(self, inp: NodeStepInput) -> StepResult:
        """One LLM node call (P4.2, §6.5): the same execute/persist path as
        `run_node` — the AI node resolves its profile via `ctx.model_profile`
        and streams `TokenEvent`s live through `ctx.emit_event` — kept as its
        own activity so the §6.5 timeout/retry envelope and workflow
        histories stay stable. P7.1 wraps this seam with the WS4 inline
        guardrail tier (check-in on the loaded inputs, check-out with
        regenerate-once-then-block on the outputs); no gateway or no
        detectors installed ⇒ the pre-P7.1 path, unchanged."""
        guard = await build_step_guard(
            self._ctx, publish=self._run_publisher(inp.run), run=inp.run, step_id=inp.node_id
        )
        return await self._execute_step(inp, guard=guard)

    @activity.defn
    @run_error_boundary
    async def test_step(self, inp: StepTestInput) -> StepTestResult:
        """Step Workbench 1.6 (D11): run one step for the editor's Test step,
        through the pipeline's own step machinery, and write nothing a run
        would: no run row, no step record, no event. What the step record
        *would* have said comes back in the result, and the API puts its spend
        on the usage ledger.

        A step that fails is the result the editor shows, not an incident, so
        it is returned rather than raised; only a fault of ours (the store
        unreachable) reaches the error boundary. One attempt: a retry would
        repeat a live send the author confirmed once."""
        records: list[StepRecord] = []
        token = _EPHEMERAL_RECORDS.set(records)
        inputs_override: dict[str, list[Item]] | None = None
        if inp.inputs_ref is not None:
            doc = await self._store().get_json(inp.inputs_ref)
            if isinstance(doc, dict):
                inputs_override = {
                    str(port): [Item.model_validate(raw) for raw in raw_items]
                    for port, raw_items in doc.items()
                    if isinstance(raw_items, list)
                }
        error: str | None = None
        status: Literal["succeeded", "failed", "needs_run"] = "succeeded"
        result: StepResult | None = None
        try:
            attempt_token = _STEP_ATTEMPT.set(1)
            try:
                result = await self._execute_step_phase(
                    NodeStepInput(run=inp.run, node_id=inp.node_id, variables=inp.variables),
                    None,
                    phase="execute",
                    attempt=1,
                    inputs_override=inputs_override,
                    item_index=inp.item_index,
                )
            finally:
                _STEP_ATTEMPT.reset(attempt_token)
        except ApplicationError as failure:
            error = str(failure)
            status = "needs_run" if failure.type == StepNeedsRealRun.__name__ else "failed"
        finally:
            _EPHEMERAL_RECORDS.reset(token)
        final = next((r for r in reversed(records) if r.status != "running"), None)
        return StepTestResult(
            node_id=inp.node_id,
            status=status,
            output_ref=result.output_ref if result is not None else None,
            emitted_ports=list(result.emitted_ports) if result is not None else [],
            ports=(final.ports or {}) if final is not None else {},
            items_in=final.items_in if final is not None else None,
            logs=final.logs if final is not None else None,
            sent=final.sent if final is not None else None,
            duration_ms=(final.duration_ms or 0) if final is not None else 0,
            tokens_in=final.tokens_in if final is not None else 0,
            tokens_out=final.tokens_out if final is not None else 0,
            cost_usd=final.cost_usd if final is not None else None,
            cost_source=final.cost_source if final is not None else None,
            provider=final.provider if final is not None else "",
            model=final.model if final is not None else "",
            variables_after=final.variables if final is not None else None,
            error=error,
            error_field=(final.error or {}).get("field") if final is not None else None,
        )

    @activity.defn
    @run_error_boundary
    async def finish_node(self, inp: ResumeStepInput) -> StepResult:
        """§17.13: the second half of a step that suspended for a callback. The
        workflow was signalled; this runs the node's `resume` over the stored
        body on the node's own queue. Safe to retry: `resume` reads what was
        stored and never calls out again."""
        return await self._execute_step(inp)

    @activity.defn
    @run_error_boundary
    async def poll_node(self, inp: ResumeStepInput) -> StepResult:
        """§17.13: one poll tick of a suspended step — `succeeded` when the
        node's `poll` reports done, `suspended` again while it is pending."""
        return await self._execute_step(inp)

    @activity.defn
    @run_error_boundary
    async def settle_waiting_step(self, inp: WaitingStepInput) -> None:
        """§17.13: a suspended step that will not be resumed. Its token is
        revoked either way, so a late callback finds nothing. On a timeout the
        step fails with `workflow.wait_timeout` — recorded, published, and
        raised typed, so the workflow's on_error handling is the ordinary one.
        On a cancel there is nothing more to say: the run's own cancel does."""
        if inp.token_id is not None:
            await self._revoke_tokens(inp.run.workspace_id, [inp.token_id])
        if inp.reason == "cancelled":
            return
        _STEP_ATTEMPT.set(inp.attempt)
        if inp.reason == "released":
            # A webhook Wait set to carry on: its items pass through, exactly as
            # a timer Wait's do — no output doc, so downstream reads upstream.
            await self._close_wait_step(inp.run, inp.node_id, inp.variables, output_ref=None)
            return
        what = "call back" if inp.kind == "callback" else "finish"
        message = f"`{inp.node_id}` did not {what} within {_duration(inp.wait_s)}."
        error = RunError.of("workflow.wait_timeout", message, node_id=inp.node_id)
        step_path = self._step_id(inp.run, inp.node_id)
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=step_path,
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="failed",
                items_out=0,
                ports={},
                variables=_state_snapshot(inp.variables),
                error={"code": error.code, "message": message},
            )
        )
        await self._publish(
            _step_complete_event(
                inp.run.run_id,
                inp.node_id,
                "failed",
                int(inp.wait_s * 1000),
                output_ref=None,
                tokens_in=0,
                tokens_out=0,
                cost_usd=0.0,
                step_path=step_path,
                items_in=None,
                items_out=0,
                ports={},
                variables=_state_snapshot(inp.variables),
            ),
            workspace_id=inp.run.workspace_id,
        )
        raise ApplicationError(message, error, type=error.code, non_retryable=True)

    @activity.defn
    @run_error_boundary
    async def prepare_wait_resume(self, inp: PrepareWaitInput) -> SuspensionInfo:
        """§17.13 a Wait "until a webhook is called" is reached: find or mint
        its token (an earlier `$execution.resume_url` may have minted it, and an
        early callback may even have spent it), mark it suspended, open the step
        and announce the wait. The workflow then waits exactly as it does for
        any suspended step."""
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        handle = await self._wait_handle(inp.run, node)
        if self._ctx.resume_tokens is None:
            raise worker_misconfigured("a resume-token store")
        await self._ctx.resume_tokens.mark_suspended(inp.run.workspace_id, handle.token_id, {})
        step_path = self._step_id(inp.run, node.id)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=step_path,
                node_type=node.type,
                step_index=definition.nodes_in_order.index(node.id),
                status="running",
            )
        )
        await self._publish(
            StepStartEvent(
                run_id=inp.run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                step_id=node.id,
                node_id=node.id,
                node_type=node.type,
                iteration=None,
                step_path=step_path,
            ),
            workspace_id=inp.run.workspace_id,
        )
        await self._publish(
            StepWaitingEvent(
                run_id=inp.run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                step_id=node.id,
                kind="callback",
                deadline=handle.expires_at,
                step_path=step_path,
            ),
            workspace_id=inp.run.workspace_id,
        )
        return SuspensionInfo(
            kind="callback",
            deadline=handle.expires_at,
            token_id=handle.token_id,
            max_wait_s=float(
                max(0, round((handle.expires_at - datetime.now(UTC)).total_seconds()))
            ),
        )

    @activity.defn
    @run_error_boundary
    async def finish_wait(self, inp: ResumeStepInput) -> StepResult:
        """§17.13 a webhook Wait was called: its output is **one item**, the
        callback's JSON body (an object as is, anything else under `body`, and
        text that is not JSON as `{"body": text}`), with the kept headers under
        `_headers`. No node method runs — the Wait has no activity of its own
        and this keeps it that way, apart from reading the stored body."""
        _, event = await self._resume_material(inp)
        assert event is not None
        text = event.body.decode("utf-8", errors="replace")
        try:
            parsed: Any = json.loads(text) if text.strip() else None
        except ValueError:
            parsed = text
        payload = dict(parsed) if isinstance(parsed, dict) else {"body": parsed}
        payload["_headers"] = dict(event.headers)
        ref = self._output_key(inp.run, inp.node_id)
        await self._store().put_json(
            ref, {"main": [Item(json=payload).model_dump(mode="json", by_alias=True)]}
        )
        await self._close_wait_step(inp.run, inp.node_id, inp.variables, output_ref=ref)
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=1,
            emitted_ports=["main"],
        )

    async def _close_wait_step(
        self, run: RunInput, node_id: str, variables: dict[str, Any], *, output_ref: str | None
    ) -> None:
        definition = await self._definition(run)
        node = next(n for n in definition.nodes if n.id == node_id)
        step_path = self._step_id(run, node_id)
        items_out = 1 if output_ref is not None else None
        ports = {"main": 1} if output_ref is not None else None
        await self._record_step(
            StepRecord(
                run_id=run.run_id,
                workspace_id=run.workspace_id,
                node_id=step_path,
                node_type=node.type,
                step_index=definition.nodes_in_order.index(node_id),
                status="succeeded",
                output_ref=output_ref,
                items_out=items_out,
                ports=ports,
                variables=_state_snapshot(variables),
            )
        )
        await self._publish(
            _step_complete_event(
                run.run_id,
                node_id,
                "succeeded",
                0,
                output_ref=output_ref,
                step_path=step_path,
                items_out=items_out,
                ports=ports,
                variables=_state_snapshot(variables),
            ),
            workspace_id=run.workspace_id,
        )

    async def _wait_handle(self, run: RunInput, node: NodeInstance) -> ResumeHandle:
        """Find or mint the webhook Wait `node`'s token in this run. The
        signal target is this activity's workflow, which is the Wait's: an
        expression step and the Wait it names share a definition, so they run
        in the same (possibly child) workflow."""
        if self._ctx.resume_tokens is None:
            raise worker_misconfigured("a resume-token store")
        _, max_wait_s, _ = _wait_webhook(node)
        wait_s = min(max_wait_s, self._ctx.settings.max_suspend_s)
        info = activity.info() if activity.in_activity() else None
        return await self._ctx.resume_tokens.prepare_wait(
            ResumeTokenRequest(
                workspace_id=run.workspace_id,
                run_id=run.run_id,
                workflow_id=(info.workflow_id or "") if info is not None else "",
                node_id=node.id,
                step_prefix=run.step_prefix,
                purpose="wait_webhook",
                expires_at=datetime.now(UTC) + timedelta(seconds=wait_s),
            )
        )

    async def _wait_urls(
        self, run: RunInput, definition: FlowDefinition, node_id: str
    ) -> dict[str, str]:
        """§17.13 `$execution.resume_url`'s map: node id → URL for each
        webhook Wait after `node_id`. Empty when there is none — the
        expression then says so, which is the author's to fix."""
        return {
            wait.id: (await self._wait_handle(run, wait)).url
            for wait in _reachable_webhook_waits(definition, node_id)
        }

    async def _resume_material(
        self, inp: ResumeStepInput
    ) -> tuple[dict[str, Any], ResumeEvent | None]:
        """What the resumed half runs on: the `state` the node suspended with
        and, for a callback, the stored body. Missing either is our fault —
        the workflow only gets here after the route stored the body and the
        activity stored the state — so it fails as platform, never retried."""
        ws = inp.run.workspace_id
        if inp.kind == "poll":
            key = poll_state_key(
                ws, inp.run.run_id, self._step_id(inp.run, inp.node_id), inp.attempt
            )
            doc = await self._store().get_json(key)
            return (dict(doc) if isinstance(doc, dict) else {}), None
        if self._ctx.resume_tokens is None:
            raise worker_misconfigured("a resume-token store")
        record = (
            None if inp.token_id is None else await self._ctx.resume_tokens.load(ws, inp.token_id)
        )
        body = None if inp.event_ref is None else await self._store().get_json(inp.event_ref)
        if record is None or not isinstance(body, dict):
            raise TamtreeRunError.of(
                "platform.unexpected",
                f"resume material missing for token {inp.token_id} (event {inp.event_ref})",
            )
        return dict(record.state or {}), resume_event_from_doc(body)

    async def _suspend(
        self,
        run: RunInput,
        node_id: str,
        impl: Any,
        exec_ctx: "_NodeExecutionContext",
        signal: StepSuspended,
        *,
        attempt: int,
    ) -> SuspensionInfo:
        """§17.13 (§5.2 step 3): turn a node's `ctx.suspend` into a suspended
        step — the token marked `suspended` with the node's state (callback) or
        the state parked in the object store (poll), the wait announced, and
        every other token this step prepared revoked. Raises into the step's
        failure envelope when the node cannot finish what it started."""
        how = signal.how
        ws = run.workspace_id
        step_path = self._step_id(run, node_id)
        if isinstance(how, CallbackWait):
            if not can_resume(impl):
                raise NodeConfigurationError(
                    "This node waits for a callback but cannot finish one (it has no"
                    " resume method). This is a fault in the node's plugin."
                )
            token_id = how.handle.token_id
            if token_id not in exec_ctx.prepared_tokens or self._ctx.resume_tokens is None:
                raise NodeConfigurationError(
                    "This node waited on a resume URL this step did not prepare."
                )
            status = await self._ctx.resume_tokens.mark_suspended(ws, token_id, signal.state)
            if status is None:
                raise StepExecutionError("The resume URL for this step is no longer valid.")
            await self._revoke_tokens(
                ws, [other for other in exec_ctx.prepared_tokens if other != token_id]
            )
            info = SuspensionInfo(
                kind="callback",
                deadline=how.handle.expires_at,
                attempt=attempt,
                token_id=token_id,
                max_wait_s=float(
                    max(0, round((how.handle.expires_at - datetime.now(UTC)).total_seconds()))
                ),
            )
        else:
            if not can_poll(impl):
                raise NodeConfigurationError(
                    "This node waits on a poll schedule but cannot poll (it has no poll"
                    " method). This is a fault in the node's plugin."
                )
            await self._revoke_tokens(ws, exec_ctx.prepared_tokens)
            wait_s = min(how.max_wait_s, self._ctx.settings.max_suspend_s)
            await self._store().put_json(
                poll_state_key(ws, run.run_id, step_path, attempt), signal.state
            )
            info = SuspensionInfo(
                kind="poll",
                deadline=datetime.now(UTC) + timedelta(seconds=wait_s),
                attempt=attempt,
                first_after_s=how.first_after_s,
                max_wait_s=wait_s,
            )
        await self._publish(
            StepWaitingEvent(
                run_id=run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                step_id=node_id,
                kind=info.kind,
                deadline=info.deadline,
                step_path=step_path,
            ),
            workspace_id=ws,
        )
        return info

    async def _revoke_tokens(self, workspace_id: str, token_ids: Sequence[str]) -> None:
        """Best effort: a revoke that fails leaves a token the §5.2 sweeper
        and its own expiry still retire, and must not mask the step's outcome."""
        if self._ctx.resume_tokens is None:
            return
        for token_id in token_ids:
            try:
                await self._ctx.resume_tokens.revoke(workspace_id, token_id)
            except Exception:
                activity.logger.warning("could not revoke resume token %s", token_id, exc_info=True)

    async def _ensure_plugin_enabled(self, workspace_id: str, node_type: str) -> None:
        """Refuse a step whose owning plugin was disabled for the workspace
        after the run started (§17.8). One indexed read per step, only when a
        plugin gate is wired and the node maps to a plugin (core nodes map
        to a plugin never listed as disabled, so the check is a fast miss)."""
        if self._ctx.plugins is None:
            return
        plugin = self._ctx.registry.node_plugins().get(node_type)
        if plugin is None:
            return
        if plugin in await self._ctx.plugins.disabled_plugins(workspace_id):
            raise ApplicationError(
                f"This step uses a node from the {plugin!r} plugin, which is turned off "
                f"for this workspace. Turn the plugin back on to run this flow.",
                non_retryable=True,
            )

    async def _execute_step(
        self, inp: NodeStepInput | ResumeStepInput, guard: "StepGuard | None" = None
    ) -> StepResult:
        """One step activity, in one of three phases (§17.13):

        - `execute` (`run_node`/`run_agent_step`, a `NodeStepInput`): the node's
          `execute`. It may suspend, which returns a `suspended` result.
        - `callback` (`finish_node`): the node's `resume` over the stored
          callback, once the workflow was signalled.
        - `poll` (`poll_node`): one call to the node's `poll`; pending returns
          `suspended` again, done finishes the step.

        All three share the loading, the failure envelope and the persistence
        below, so a resumed step's row, ledger entry and events are exactly an
        ordinary step's.
        """
        activity.heartbeat()
        if isinstance(inp, NodeStepInput):
            phase: Literal["execute", "callback", "poll"] = "execute"
            attempt = activity.info().attempt + inp.attempt_base
        else:
            phase, attempt = inp.kind, inp.attempt
        attempt_token = _STEP_ATTEMPT.set(attempt)
        try:
            return await self._execute_step_phase(inp, guard, phase=phase, attempt=attempt)
        finally:
            _STEP_ATTEMPT.reset(attempt_token)

    async def _execute_step_phase(
        self,
        inp: NodeStepInput | ResumeStepInput,
        guard: "StepGuard | None",
        *,
        phase: Literal["execute", "callback", "poll"],
        attempt: int,
        inputs_override: dict[str, list[Item]] | None = None,
        item_index: int | None = None,
    ) -> StepResult:
        definition = await self._definition(inp.run)
        manifests = await self._manifests(inp.run.workspace_id)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        manifest = manifests.get(node.type)
        impl = None if manifest is None else self._node_impl(node.type, manifest)
        if impl is None:
            raise ApplicationError(
                f"no node implementation registered for {node.type!r}", non_retryable=True
            )
        await self._ensure_plugin_enabled(inp.run.workspace_id, node.type)
        inputs = (
            dict(inputs_override)
            if inputs_override is not None
            else await self._load_inputs(inp.run, definition, manifests, inp.node_id)
        )
        if item_index is not None:
            # Test step on one item (`item`): the bench's item stepper.
            main = inputs.get("main", [])
            inputs["main"] = main[item_index : item_index + 1] if item_index >= 0 else []
        if manifests[node.type].kind == "trigger":
            # Triggered runs (P3.2): the ingress persisted the inbound payload
            # at run creation; inject it as the trigger node's input. A nested
            # pipeline-as-tool call (P4.10c) stages its input under the
            # prefixed key instead of clobbering the parent's trigger doc.
            doc = await self._store().get_json(
                nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, inp.run.step_prefix)
            )
            if isinstance(doc, dict):
                for port, raw_items in doc.items():
                    inputs.setdefault(port, []).extend(
                        Item.model_validate(raw) for raw in raw_items
                    )
        # `$node(...)` sources: every other node's output doc, so only for a
        # step that can read them. Loading them unconditionally made a run of
        # N steps fetch ~N² docs from the object store.
        node_items = (
            await self._load_node_items(inp.run, definition, manifests, inp.node_id)
            if _mentions_node(node.params)
            else {}
        )
        # Phase 0 (assets): the node sees a workspace-bound store handle, so
        # `put_binary` writes under `ws/{ws}/…` and `get_binary` rejects a
        # forged cross-tenant `storage_key` before dereference (§10.3-style
        # wrapper; 01-current-state.md §6).
        ws_store = WorkspaceObjectStore(self._store(), inp.run.workspace_id)
        # §17.13 `$execution.resume_url`: minted now, because minting is I/O and
        # evaluating an expression is not. Only for a step that mentions it.
        resume_urls = (
            await self._wait_urls(inp.run, definition, node.id)
            if _mentions_resume_url(node.params)
            else {}
        )
        resume_state: dict[str, Any] = {}
        event: ResumeEvent | None = None
        if isinstance(inp, ResumeStepInput):
            resume_state, event = await self._resume_material(inp)
        # Step Workbench 1.5 (D8): the side-effect guard. A test (an eval case
        # run, or an editor run in dry-run mode) dry-runs a side-effecting step
        # that is neither mocked (mocked steps never reach here) nor allowed
        # live, or refuses it before it executes when it cannot dry-run.
        effect: SideEffectMode | None = None
        if phase == "execute" and manifest is not None:
            options = await self._run_options(inp.run)
            effect = side_effect_mode(
                node,
                manifest,
                guarded=inp.run.simulate or options.dry_run,
                live=options.live,
            )
        exec_ctx = _NodeExecutionContext(
            run=inp.run,
            node=node,
            inputs=inputs,
            node_items=node_items,
            store=ws_store,
            models=self._ctx.models,
            # The Agent step's reads (`ctx.resolve_agent` / `ctx.skill_versions`):
            # the same published-agent and pinned-skill sources the crew harness
            # runs on, bound below to this run's workspace.
            agents=self._ctx.agents,
            skills=self._ctx.skills,
            # §17.6 `ctx.run_tool`: the Agent step's tool loop runs on the same
            # runtime the crew harness does.
            tool_runtime=self._ctx.tool_runtime,
            publish=self._run_publisher(inp.run),
            credential_provider=self._credential_provider(),
            # P14 Phase 1: the workspace Asset Library seam (`ctx.assets`).
            # `Save Asset` graduates run bytes into a durable library object;
            # `Load/List Asset` read them back. Bound to this run/workspace so
            # the node can never reach another tenant's library; None when the
            # worker has no DB handle (in-memory/dev boots).
            assets=self._asset_store(ws_store, inp.run),
            # P2.1 / P6.2: the one retrieval seam, behind both `ctx.knowledge()`
            # and `ctx.knowledge_search()`. Passed straight through — it is
            # already workspace-scoped per call, so unlike the asset store it
            # needs no per-run binding. None on a worker booted without one, and
            # the node then fails loudly (I4).
            retriever=self._ctx.retriever,
            # P9.1: the write half, behind `ctx.indexing()`. Passed straight
            # through for the same reason the retriever is — it scopes every
            # call by workspace itself, so there is nothing to bind per run.
            indexer=self._ctx.indexer,
            egress_block_private=self._ctx.settings.egress_block_private,
            # §6.7 `$vars`: the snapshot the workflow sent with this dispatch.
            variables=inp.variables,
            # WS4: the detectors a `Check` node names, reaching the same
            # backends a crew reaches. Empty on a worker booted without them.
            detectors=self._ctx.registry.guardrails(),
            guardrails=self._ctx.guardrails,
            # §17.13: the clouds the Cloud Function node can call. Handed over
            # the way detectors are, so the node never touches the registry.
            function_providers=self._ctx.registry.function_providers(),
            # sheet-records: the lists the Records nodes read, handed over the
            # same way, so the nodes never touch the registry either.
            record_sources=self._ctx.registry.record_sources(),
            public_url=self._ctx.settings.public_url,
            # §17.13: where `ctx.prepare_resume` mints a token, and the ceiling
            # it caps a wait at.
            resume_tokens=self._ctx.resume_tokens,
            max_suspend_s=self._ctx.settings.max_suspend_s,
            # Digest: `ctx.digests` for the Add to Digest step, bound to this
            # step so a retried attempt re-adds nothing (`source_ref`).
            digests=self._digest_handle(inp.run, node.id),
            # §17.13: what `ctx.state()` answers in `resume`/`poll`.
            state=resume_state,
            resume_urls=resume_urls,
            dry_run=effect == "dry_run",
        )
        step_index = definition.nodes_in_order.index(inp.node_id)
        started = time.monotonic()
        step_path = self._step_id(inp.run, inp.node_id)
        # S2: the input count is knowable now, before the step runs, and it is
        # the half of `items in → out` a *running* row can honestly show. The
        # output half arrives with the terminal write; `record_step` coalesces,
        # so neither erases the other.
        items_in = _items_in(inputs)
        # A resumed half (§17.13) is the same step, already opened: its row is
        # `running` and its start event went out when it was dispatched.
        if phase == "execute":
            await self._record_step(
                StepRecord(
                    run_id=inp.run.run_id,
                    workspace_id=inp.run.workspace_id,
                    node_id=step_path,
                    node_type=node.type,
                    step_index=step_index,
                    status="running",
                    items_in=items_in,
                )
            )
            await self._publish(
                StepStartEvent(
                    run_id=inp.run.run_id,
                    seq=0,
                    ts=datetime.now(UTC),
                    step_id=inp.node_id,
                    node_id=inp.node_id,
                    node_type=node.type,
                    iteration=None,
                    step_path=step_path,
                ),
                workspace_id=inp.run.workspace_id,
            )
        suspension: SuspensionInfo | None = None
        pending: PollOutcome | None = None
        try:
            # Heartbeat in the background for as long as the node runs: the
            # 30 s heartbeat timeout is worker-crash detection, not a duration
            # ceiling (see `_heartbeating`). Covers the guardrail passes too —
            # a detector calling out to a gateway is just as slow as a node.
            async with _heartbeating(_STEP_HEARTBEAT_S):
                if effect == "blocked":
                    assert manifest is not None
                    raise NodeConfigurationError(blocked_step_message(node, manifest))
                if phase == "execute":
                    if guard is not None:
                        # WS4 in-pass inside the failure envelope: a guardrail
                        # block records/publishes its decision, then fails the
                        # step through the same path as any node error (ledger +
                        # failed StepRecord).
                        exec_ctx.replace_inputs(await guard.check_inputs(inputs))
                    try:
                        outputs = await impl.execute(exec_ctx)
                    except StepSuspended as signal:
                        if _EPHEMERAL_RECORDS.get() is not None:
                            raise StepNeedsRealRun(_NEEDS_REAL_RUN) from None
                        # §17.13: not an error — the node handed its work off.
                        # Anything wrong with *how* it suspended raises from
                        # here into the failure envelope below.
                        suspension = await self._suspend(
                            inp.run, node.id, impl, exec_ctx, signal, attempt=attempt
                        )
                        outputs = {}
                    except BaseExceptionGroup as group:
                        # Raised inside an `asyncio.TaskGroup`, the signal comes
                        # wrapped — and a `BaseExceptionGroup` is not an
                        # `Exception`, so unhandled it would escape the envelope
                        # entirely. One suspension belongs to one step.
                        if group.subgroup(StepSuspended) is None:
                            raise
                        raise NodeConfigurationError(
                            "This node suspended from inside a group of concurrent tasks."
                            " A step suspends once, after its tasks have finished."
                        ) from None
                    if guard is not None and suspension is None:
                        outputs = await guard.check_outputs(
                            outputs, regenerate=lambda: impl.execute(exec_ctx)
                        )
                elif phase == "callback":
                    assert event is not None  # loaded with the phase
                    outputs = await _call_resume(impl, exec_ctx, event)
                else:
                    outcome = await _call_poll(impl, exec_ctx)
                    if outcome.done:
                        outputs = outcome.output or {}
                    else:
                        pending, outputs = outcome, {}
            # §6.7 `$vars`: check what the step wrote against the flow's
            # declarations, inside the failure envelope — a variable written
            # with the wrong type fails the step like any other node error,
            # rather than poisoning the run's state for everything downstream.
            if exec_ctx.variable_updates:
                exec_ctx.variable_updates = coerce_variable_updates(
                    definition.variables, exec_ctx.variable_updates
                )
        except Exception as error:
            # §17.13 (§5.2 step 4): a step that failed after preparing a resume
            # token revokes it, so a late callback finds nothing to resume.
            await self._revoke_tokens(inp.run.workspace_id, exec_ctx.prepared_tokens)
            duration_ms = int((time.monotonic() - started) * 1000)
            # Tokens burned by the failing attempt are real spend: price and
            # ledger them on the failed step too (P4.9).
            usage = await self._price_usage(exec_ctx.usage)
            bag = _step_error_bag(error)
            findings = capped_findings(exec_ctx.findings)
            await self._record_step(
                StepRecord(
                    run_id=inp.run.run_id,
                    workspace_id=inp.run.workspace_id,
                    node_id=step_path,
                    node_type=node.type,
                    step_index=step_index,
                    status="failed",
                    duration_ms=duration_ms,
                    # S2: a step that raised emitted nothing, and that is a
                    # measured zero rather than an unknown — `50 → 0` on the
                    # failing row is exactly the reading that locates the break.
                    items_in=items_in,
                    items_out=0,
                    ports={},
                    # Architect §3.2: capture state on a failure too. "What was
                    # `$vars` when it broke" is the question a failure is asked,
                    # and a success-only write cannot answer it. No updates:
                    # D-V4 means a failed node wrote nothing, so this is exactly
                    # what the step was dispatched with.
                    variables=_state_snapshot(inp.variables),
                    # D16 (F): what it printed before it broke — the half of a
                    # failed step the author actually reads. Reported by the
                    # node before it raised, so this is the same buffer the
                    # success path drains.
                    logs=capped_logs(exec_ctx.logs),
                    sent=exec_ctx.sent_record(),
                    findings=findings,
                    error={
                        **bag,
                        # T3.2: how many items went down with this step. A step
                        # runs once per input item and fails as a whole, so a
                        # failure at item 47 of 50 loses the 46 that worked —
                        # the run detail's banner turns this number into the
                        # nudge toward a Loop. Stringified like every other
                        # value in this bag (and in `runs.error`), so the shape
                        # existing readers see is unchanged.
                        "input_items": str(len(inputs.get("main", []))),
                    },
                    tokens_in=usage.tokens_in,
                    tokens_out=usage.tokens_out,
                    cost_usd=usage.cost_usd,
                    cost_source=usage.cost_source,
                    provider=usage.provider,
                    model=usage.model,
                )
            )
            await self._publish(
                _step_complete_event(
                    inp.run.run_id,
                    inp.node_id,
                    "failed",
                    duration_ms,
                    output_ref=None,
                    tokens_in=usage.tokens_in,
                    tokens_out=usage.tokens_out,
                    cost_usd=float(usage.cost_usd or 0),
                    step_path=step_path,
                    items_in=items_in,
                    items_out=0,
                    ports={},
                    variables=_state_snapshot(inp.variables),
                    # The editor's copy of a Code step's failure line — it reads
                    # SSE, not the step row the run page reads.
                    error_line=_bag_line(bag),
                    code_hash=bag.get("code_hash"),
                    dry_run=effect == "dry_run",
                ),
                workspace_id=inp.run.workspace_id,
            )
            # A node raising is a handled domain event, not a worker fault: the
            # on_error matrix, the bounded retries, the failed StepRecord above,
            # and the error-flow dispatch all treat it as expected, and the user
            # sees it as a failed run carrying this error. So surface it BENIGN —
            # Temporal logs the activity failure at DEBUG instead of WARNING, so
            # one user's flaky node can't flood the worker log with a traceback on
            # every attempt. `type` mirrors Temporal's own default wrapping, so the
            # workflow's EXPR_ERROR mapping and the persisted error code are
            # unchanged; an already-typed ApplicationError (a structural fault
            # raised with its own category) keeps it and stays loud.
            if isinstance(error, ApplicationError):
                raise
            raise ApplicationError(
                str(error),
                # A failure the author caused — a §6.7 expression that does
                # not work out, or a node that says it is misconfigured — is
                # their configuration, and the run banner has to say so rather
                # than apologise for an outage. `field` rides along so the
                # editor can open the offending parameter.
                *_authoring_run_error(error, inp.node_id),
                # C1: what the step found, for the `on_error` item the
                # workflow builds when this step routes its failure on.
                *findings_detail(findings),
                type=type(error).__name__,
                category=ApplicationErrorCategory.BENIGN,
                # …with one exception: a node that says it is *misconfigured*
                # can never succeed on attempt two, so retrying only delays the
                # failure and buries its message under
                # RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED — the original
                # crew-lead-in-a-pipeline bug this plan opened with. `packages/ai`
                # may not import temporalio (§20.2), so `NodeConfigurationError`
                # is how a node carries that intent across the layer boundary.
                # An expression error is deterministic for the same reason: the
                # inputs a retry re-evaluates are the ones already loaded.
                # `StepExecutionError` is deliberately **not** in this list even
                # though it is classified above: it says whose failure this is,
                # not whether repeating it could help, and a step that ran and
                # went wrong keeps the retry budget it has always had — unless
                # the node says otherwise (below).
                #
                # §17.13: the same holds for a node's `resume`, which reads a
                # stored callback — it will fail the same way every time. The
                # workflow's re-dispatch (D-CF11) is how that step is retried.
                #
                # 2.8.0: a `StepExecutionError` raised with `retryable=False`
                # is the node passing on the other side's word that the answer
                # will not change — a Cloud Function that rejected its input
                # would otherwise be re-run, minutes each time, to say so again.
                #
                # A `TamtreeRunError` carries its own answer: only a
                # `transient.*` code (a provider that was busy) is worth
                # another attempt.
                non_retryable=(
                    isinstance(error, NodeConfigurationError | ExpressionError)
                    or (isinstance(error, StepExecutionError) and not error.retryable)
                    or (isinstance(error, TamtreeRunError) and not error.error.retryable)
                    or phase == "callback"
                ),
            ) from error
        finally:
            await exec_ctx.aclose()
        if suspension is not None:
            return StepResult(step_id=inp.node_id, status="suspended", suspension=suspension)
        if pending is not None:
            assert isinstance(inp, ResumeStepInput) and inp.deadline is not None
            return StepResult(
                step_id=inp.node_id,
                status="suspended",
                suspension=SuspensionInfo(
                    kind="poll",
                    deadline=inp.deadline,
                    attempt=attempt,
                    retry_after_s=pending.retry_after_s,
                ),
            )
        # A token the node prepared and then did not wait on (it finished after
        # all) must not stay resumable.
        await self._revoke_tokens(inp.run.workspace_id, exec_ctx.prepared_tokens)
        activity.heartbeat()
        ref = self._output_key(inp.run, inp.node_id)
        stored = {
            port: [item.model_dump(mode="json", by_alias=True) for item in items]
            for port, items in outputs.items()
        }
        await self._store().put_json(ref, stored)
        duration_ms = int((time.monotonic() - started) * 1000)
        usage = await self._price_usage(exec_ctx.usage)
        # S2: the same dict `emitted_ports` is derived from, counted instead of
        # filtered — so the per-port breakdown and the branch-pruning decision
        # can never disagree about what this step emitted.
        ports = _port_counts(outputs)
        items_out = sum(ports.values())
        # §6.7: what the run remembers now this step is done — dispatched state
        # plus this step's own writes, which are already type-checked against
        # the declarations above.
        state = _state_snapshot(inp.variables, exec_ctx.variable_updates)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=step_path,
                node_type=node.type,
                step_index=step_index,
                status="succeeded",
                output_ref=ref,
                duration_ms=duration_ms,
                tokens_in=usage.tokens_in,
                tokens_out=usage.tokens_out,
                cost_usd=usage.cost_usd,
                cost_source=usage.cost_source,
                provider=usage.provider,
                model=usage.model,
                items_in=items_in,
                items_out=items_out,
                ports=ports,
                variables=state,
                logs=capped_logs(exec_ctx.logs),
                sent=exec_ctx.sent_record(),
                findings=capped_findings(exec_ctx.findings),
                output_preview=capped_output_preview(stored),
            )
        )
        await self._publish(
            _step_complete_event(
                inp.run.run_id,
                inp.node_id,
                "succeeded",
                duration_ms,
                output_ref=ref,
                tokens_in=usage.tokens_in,
                tokens_out=usage.tokens_out,
                cost_usd=float(usage.cost_usd or 0),
                step_path=step_path,
                items_in=items_in,
                items_out=items_out,
                ports=ports,
                variables=state,
                dry_run=effect == "dry_run",
            ),
            workspace_id=inp.run.workspace_id,
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=sum(len(items) for items in outputs.values()),
            tokens=usage.tokens_in + usage.tokens_out,
            cost_usd=float(usage.cost_usd or 0),
            emitted_ports=sorted(port for port, items in outputs.items() if items),
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
            # §6.7 `$vars`: only a succeeded step reports its writes. Every
            # failure path returns or raises before here, which is what makes
            # "a failed node writes nothing" true by construction (D-V4).
            variable_updates=exec_ctx.variable_updates,
        )

    @activity.defn
    @run_error_boundary
    async def create_scheduled_run(self, inp: ScheduleFireInput) -> TriggeredRun | None:
        """One Schedule fire → one queued run (P3.3, §6.2). None when the
        flow is inactive/unpublished (the fire is skipped, not failed). The
        fire's workflow id keys idempotency, so activity retries never create a
        second run. The store records the fire on the trigger's health row in
        the same transaction (P12.2 TR10e)."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        return await self._ctx.runs.create_triggered_run(
            inp.workspace_id,
            inp.flow_id,
            "schedule",
            idempotency_key=f"sched:{activity.info().workflow_id}",
            trigger_id=inp.trigger_id,
        )

    @activity.defn
    @run_error_boundary
    async def execute_poll(self, inp: PollFireInput) -> list[TriggeredRun]:
        """P12.1 TR1 poll fire (§6.2, tq-io): fetch → dedupe against the durable
        cursor → (only when there is something new) create the run(s) with the
        items as trigger input. Returns the runs the workflow should start
        (empty = nothing new / trigger gone / admission-skipped). Fail-soft
        (I8): fetch/parse failures raise for bounded retries, then the workflow
        records the error on `trigger_state`; one dead endpoint never poisons
        other triggers or tenants."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        runs = self._ctx.runs
        idem_prefix = f"poll:{activity.info().workflow_id}:"

        # Recover a fire that committed but crashed before returning: the cursor
        # already advanced, so re-fetching would find nothing — hand its runs back.
        recovered = await runs.poll_fire_runs(inp.workspace_id, idempotency_prefix=idem_prefix)
        if recovered:
            return recovered

        trigger = await runs.load_poll_trigger(inp.workspace_id, inp.trigger_id)
        if trigger is None or not trigger.enabled:
            return []  # deactivated/deleted between the fire and the run
        config = trigger.config
        if config.get("records_trigger"):
            return await self._records_poll(inp, trigger, idem_prefix)
        # H8: a declarative trigger's address lives in its spec's operation, not
        # in a `url` param, and its records arrive already extracted by the
        # operation's own `record_path` — so `items_path` is empty for it.
        declarative_type = config.get("declarative_type")
        watermark: str | None = None
        if isinstance(declarative_type, str) and declarative_type:
            body, watermark = await self._declarative_poll(
                inp.workspace_id, declarative_type, trigger
            )
            items_path = ""
        else:
            url = config.get("url")
            if not isinstance(url, str) or not url.strip():
                await runs.record_trigger_state(
                    inp.workspace_id,
                    inp.trigger_id,
                    status="error",
                    error="the trigger has no address configured",
                )
                return []
            body = await self._fetch_poll(inp.workspace_id, url, config.get("credentials") or {})
            items_path = str(config.get("items_path") or "")
        try:
            diff = diff_poll_items(
                body,
                items_path=items_path,
                dedupe_key=str(config.get("dedupe_key") or "id"),
                seen_keys=trigger.seen_keys,
                baselined=bool(trigger.cursor.get("baselined")),
                filter_expr=str(config.get("filter") or ""),
            )
        except FeedTooLargeError as error:
            # Deterministic for this response — retrying cannot shrink the feed,
            # so skip the bounded retries and record the (sanitized) error now.
            # BENIGN: a user's oversized feed is expected fail-soft, not a worker
            # fault — Temporal logs it at DEBUG so it never spams the worker log.
            raise ApplicationError(
                str(error),
                type="PollFetchError",
                non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        # The watermark rides in the same durable cursor dict as `baselined`, and
        # is written in the same transaction as the dedupe state — so a poll that
        # fails, or whose state write fails, advances neither (H8).
        next_cursor = (
            {**diff.next_cursor, "newest_seen": watermark}
            if watermark is not None
            else diff.next_cursor
        )
        if not diff.new_items:
            # Baseline (no backfill), unchanged feed, or everything filtered
            # out: advance dedupe state, no run. `filtered` is its own status so
            # "my trigger never fires" is answerable without guessing — the
            # filter said no, the endpoint is fine.
            await runs.record_trigger_state(
                inp.workspace_id,
                inp.trigger_id,
                status="filtered" if diff.filtered_count else "ok",
                cursor=next_cursor,
                seen_keys=diff.next_seen,
                error=diff.filter_error,
                filtered_delta=diff.filtered_count,
            )
            return []

        fire_mode = str(config.get("fire_mode") or "batch")
        specs: list[PolledRunSpec] = []
        for index, batch in enumerate(_poll_batches(diff.new_items, fire_mode)):
            run_id = str(uuid7())
            input_ref = trigger_input_key(inp.workspace_id, run_id)
            # Persist the items BEFORE the admission tx: a crash here leaves a
            # harmless orphan object, and the engine reads them back at this key.
            await self._store().put_json(
                input_ref,
                {"main": [{"json": item, "binary": None} for item in batch]},
            )
            specs.append(
                PolledRunSpec(
                    run_id=run_id, idempotency_key=f"{idem_prefix}{index}", input_ref=input_ref
                )
            )

        created = await runs.create_polled_run(
            inp.workspace_id,
            inp.flow_id,
            inp.trigger_id,
            specs=specs,
            cursor=next_cursor,
            seen_keys=diff.next_seen,
            sample={"item": diff.new_items[0]},
            # TR10b: a fire that creates runs can still have filtered items —
            # and when the filter is *broken* it fails open, so this path (not
            # the no-new-items one) is where its error must land or a malformed
            # filter would never surface on the health row.
            error=diff.filter_error,
            filtered_delta=diff.filtered_count,
        )
        if created is None:
            # Admission skipped (inactive flow / budget / quota): the cursor did
            # not advance, so the next fire re-persists fresh objects under new
            # run ids — delete these so repeated skips never accumulate orphans.
            for spec in specs:
                with contextlib.suppress(Exception):
                    await self._store().delete_prefix(spec.input_ref)
            return []
        return created

    async def _records_poll(
        self, inp: PollFireInput, trigger: "PolledTrigger", idem_prefix: str
    ) -> list[TriggeredRun]:
        """One check of a record trigger (sheet-records SR4.1).

        The shipped poll's shape, with the trigger node doing the reading: it
        says which records are new, then takes each for the run that will work
        on it — the run id is minted first so the claim can name it — and only
        then are the runs admitted. A run refused admission hands its records
        straight back, and the dedupe state does not advance for them, so the
        next check offers them again. Failures land on the trigger's health row
        through the same BENIGN `PollFetchError` as any other poll.
        """
        assert self._ctx.runs is not None  # checked by the caller
        runs = self._ctx.runs
        config = trigger.config
        impl: Any = self._ctx.registry.nodes().get(_RECORDS_TRIGGER)
        if impl is None:
            raise ApplicationError(
                "this trigger's node is not installed on this worker",
                type="PollFetchError",
                non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            )
        node = NodeInstance(
            id=str(config.get("node_id") or "trigger"),
            type=_RECORDS_TRIGGER,
            position=(0.0, 0.0),
            # Every param the node declared, which the trigger row snapshots.
            params={
                key: value
                for key, value in config.items()
                if key not in {"node_id", "credentials", "records_trigger"}
                and not key.startswith("_")
            },
            credentials={str(k): str(v) for k, v in (config.get("credentials") or {}).items()},
        )

        def context(run_id: str) -> _NodeExecutionContext:
            return _NodeExecutionContext(
                run=RunInput(
                    run_id=run_id,
                    flow_id=inp.flow_id,
                    flow_version=1,
                    workspace_id=inp.workspace_id,
                ),
                node=node,
                inputs={"main": []},
                node_items={},
                store=WorkspaceObjectStore(self._store(), inp.workspace_id),
                credential_provider=self._credential_provider(),
                egress_block_private=self._ctx.settings.egress_block_private,
                record_sources=self._ctx.registry.record_sources(),
                public_url=self._ctx.settings.public_url,
            )

        try:
            check = await impl.check(
                context(f"check-{inp.trigger_id}"),
                seen=trigger.seen_keys,
                baselined=bool(trigger.cursor.get("baselined")),
            )
            fire_mode = str(config.get("fire_mode") or "per_item")
            groups = (
                [[record] for record in check.new]
                if fire_mode == "per_item"
                else ([check.new] if check.new else [])
            )
            specs: list[PolledRunSpec] = []
            started: list[str] = []
            sample: dict[str, Any] | None = None
            for index, group in enumerate(groups):
                run_id = str(uuid7())
                held = await impl.claim(context(run_id), group)
                if not held:
                    continue  # another run took them first
                items = [
                    {"json": {**r.fields, "_record": r.ref.model_dump(mode="json")}} for r in held
                ]
                sample = sample or {"item": items[0]["json"]}
                input_ref = trigger_input_key(inp.workspace_id, run_id)
                await self._store().put_json(
                    input_ref, {"main": [{**item, "binary": None} for item in items]}
                )
                specs.append(
                    PolledRunSpec(
                        run_id=run_id,
                        idempotency_key=f"{idem_prefix}{index}",
                        input_ref=input_ref,
                    )
                )
                started.extend(impl.record_key(r) for r in held)
        except (StepExecutionError, NodeConfigurationError) as error:
            # The source's own plain refusal ("Share it with … as an Editor") —
            # written for the person who owns the flow, so it is the message.
            raise ApplicationError(
                str(error).removeprefix("Records: "),
                type="PollFetchError",
                non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except Exception as error:
            raise ApplicationError(
                "the list could not be read",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        next_cursor = {**trigger.cursor, "baselined": True}
        seen = list(dict.fromkeys([*check.seen, *started]))
        if not specs:
            await runs.record_trigger_state(
                inp.workspace_id,
                inp.trigger_id,
                status="ok",
                cursor=next_cursor,
                seen_keys=seen,
            )
            return []
        created = await runs.create_polled_run(
            inp.workspace_id,
            inp.flow_id,
            inp.trigger_id,
            specs=specs,
            cursor=next_cursor,
            seen_keys=seen,
            sample=sample,
        )
        if created is None:
            # Not admitted: give the records back and forget the objects, so
            # the next check finds them free and offers them again.
            for spec in specs:
                with contextlib.suppress(Exception):
                    await impl.release_claims(context(spec.run_id), outcome="not_started")
                with contextlib.suppress(Exception):
                    await self._store().delete_prefix(spec.input_ref)
            return []
        return created

    @activity.defn
    @run_error_boundary
    async def sample_poll(self, inp: PollSampleInput) -> PollSampleOutcome:
        """Version clarity D1b: fetch a polling trigger's source once, for the
        author, on the draft. The fetch is a live fire's — `_fetch_poll` or
        `_declarative_poll`, SafeHttpClient, the trigger's own credentials —
        and the item selection and filter are `polling.sample_poll_items`, the
        same ones a fire applies. What a fire does *after* that is all left
        out: no `trigger_state` read or write, no dedupe, no run. So a sample
        never moves a live trigger's cursor, and an item seen in a sample
        still fires once it is new to the live trigger.

        A fetch failure comes back as `error` (the sanitized message a fire
        would record), not as an exception: it is the answer to "what does my
        endpoint return", and the editor shows it as one."""
        config = inp.config
        declarative_type = config.get("declarative_type")
        try:
            if isinstance(declarative_type, str) and declarative_type:
                # No cursor: a sample asks for the feed as a first poll would.
                trigger = PolledTrigger(config=config, enabled=True, cursor={}, seen_keys=[])
                body, _ = await self._declarative_poll(inp.workspace_id, declarative_type, trigger)
                items_path = ""
            else:
                url = config.get("url")
                if not isinstance(url, str) or not url.strip():
                    return PollSampleOutcome(error="the trigger has no address configured")
                body = await self._fetch_poll(
                    inp.workspace_id, url, config.get("credentials") or {}
                )
                items_path = str(config.get("items_path") or "")
            sample = sample_poll_items(
                body, items_path=items_path, filter_expr=str(config.get("filter") or "")
            )
        except ApplicationError as error:
            if error.type != "PollFetchError":
                raise
            return PollSampleOutcome(error=str(error.message))
        except Exception:
            # An items path that does not resolve against this body, say. Said
            # without the body or the URL, like every poll error (LL6).
            return PollSampleOutcome(error="the response could not be read as items")
        fire_mode = str(config.get("fire_mode") or "batch")
        return PollSampleOutcome(
            items=sample.items,
            run_items=sample.items[:1] if fire_mode == "per_item" else sample.items,
            total=sample.total,
            filtered_count=sample.filtered_count,
            filter_error=sample.filter_error,
        )

    async def _declarative_poll(
        self, workspace_id: str, node_type: str, trigger: "PolledTrigger"
    ) -> tuple[Any, str | None]:
        """One poll of a declarative trigger (H8): its records, and the watermark.

        The failure envelope is the shipped poll's, deliberately — a vendor being
        unreachable is an expected fail-soft outcome recorded on the trigger's
        health row (I8), not a worker fault, and a declarative trigger that
        reported failures differently would need its own runbook. So the same
        BENIGN `PollFetchError` comes out, with the same sanitized message: no
        URL, no secret, nothing that could leak into `trigger_state` (LL6).
        """
        if self._ctx.declarative_nodes is None:
            raise ApplicationError(
                "this worker cannot run declarative triggers", non_retryable=True
            )
        config = trigger.config
        params = {
            key: value
            for key, value in config.items()
            if key not in _POLL_CONFIG_KEYS and not key.startswith("_")
        }
        credential: dict[str, str] | None = None
        provider = self._credential_provider()
        refs = config.get("credentials") or {}
        if isinstance(refs, dict) and refs and provider is not None:
            credential_id = next(iter(refs.values()), None)
            if credential_id:
                credential = await provider.get(workspace_id, str(credential_id))
        client = SafeHttpClient(
            block_private=self._ctx.settings.egress_block_private,
            max_response_bytes=self._ctx.settings.max_poll_response_bytes,
        )
        try:
            return await self._ctx.declarative_nodes.run_trigger_poll(
                workspace_id,
                node_type,
                params=params,
                credential=credential,
                watermark=(
                    str(trigger.cursor.get("newest_seen"))
                    if trigger.cursor.get("newest_seen")
                    else None
                ),
                http=client,
            )
        except KeyError as error:
            # The spec was deleted (or renamed) out from under a live trigger.
            # Non-retryable: no amount of waiting brings it back, and the health
            # row is where the operator should read about it.
            raise ApplicationError(
                "this trigger's extension is no longer installed",
                type="PollFetchError",
                non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except ResponseTooLargeError as error:
            raise ApplicationError(
                "the endpoint returned too much data",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except Exception as error:
            raise ApplicationError(
                "the endpoint could not be reached",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        finally:
            await client.aclose()

    async def _fetch_poll(
        self, workspace_id: str, url: str, credential_refs: dict[str, Any]
    ) -> Any:
        """GET the endpoint through SafeHttpClient (SSRF/egress by construction,
        size-capped) with optional §7 auth decrypted in this worker. Failures
        raise a *sanitized* ApplicationError (no URL/secret) for the bounded
        retry + fail-soft path."""
        headers = await self._poll_auth_headers(workspace_id, credential_refs)
        client = SafeHttpClient(
            block_private=self._ctx.settings.egress_block_private,
            max_response_bytes=self._ctx.settings.max_poll_response_bytes,
        )
        # BENIGN category: a user's endpoint being unreachable / oversized / 4xx
        # is an expected fail-soft outcome (I8) recorded on the trigger's health
        # row — not a worker fault. Temporal then logs the activity failure at
        # DEBUG instead of WARNING, so one broken user URL can't flood the worker
        # log with a traceback on every poll (retry behaviour is unchanged).
        try:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            return response.json()
        except ResponseTooLargeError as error:
            raise ApplicationError(
                "the endpoint returned too much data",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except httpx.HTTPStatusError as error:
            raise ApplicationError(
                f"the endpoint returned HTTP {error.response.status_code}",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except (httpx.HTTPError, ValueError) as error:
            # ValueError covers EgressPolicyError + JSON decode; the message stays
            # generic so no URL or secret leaks into trigger_state (LL6).
            raise ApplicationError(
                "the endpoint could not be reached",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        finally:
            await client.aclose()

    async def _poll_auth_headers(
        self, workspace_id: str, credential_refs: dict[str, Any]
    ) -> dict[str, str]:
        """Resolve at most one bound HTTP credential (§7, decrypted in-worker)
        into request headers — bearer > basic > api_key. No binding = no auth;
        a bound credential with no usable secret (e.g. an empty token) also
        sends none, matching `credential_auth_headers` everywhere else."""
        provider = self._credential_provider()
        if not credential_refs or provider is None:
            return {}
        for type_ in ("bearer", "basic_auth", "api_key"):
            credential_id = credential_refs.get(type_)
            if not credential_id:
                continue
            data = await provider.get(workspace_id, str(credential_id))
            return credential_auth_headers(type_, data)
        return {}

    @activity.defn
    @run_error_boundary
    async def record_poll_error(self, inp: RecordPollErrorInput) -> None:
        """Fail-soft (I8): persist the workflow's sanitized poll error on
        `trigger_state` after the fetch retries are exhausted."""
        if self._ctx.runs is None:
            return
        await self._ctx.runs.record_trigger_state(
            inp.fire.workspace_id, inp.fire.trigger_id, status="error", error=inp.message
        )

    @activity.defn
    @run_error_boundary
    async def persist_error_output(self, inp: PersistErrorOutputInput) -> StepResult:
        """Materialize the §6.6 error item for continue/error_output routing:
        `continue` emits it on "main", `error_output` on the "error" port."""
        ref = self._output_key(inp.run, inp.node_id)
        payload: dict[str, Any] = {"error": {"code": inp.code, "message": inp.message}}
        # C1: a step that reported findings hands them on, so the branch
        # that handles the failure can act on *what* was wrong — a revise
        # loop back to the step that wrote the input, say. Absent, not `[]`,
        # when there were none: the item keeps the shape it has always had.
        if inp.findings:
            payload["findings"] = inp.findings
        item = {"json": payload, "binary": None}
        await self._store().put_json(ref, {inp.port: [item]})
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="failed",
                output_ref=ref,
                error={"code": inp.code, "message": inp.message},
                findings=inp.findings,
                # S2: the §6.6 error item is one item on one port. Whether the
                # step *received* anything is not knowable here — this activity
                # materialises a routing decision, it does not load inputs.
                items_out=1,
                ports={inp.port: 1},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="failed",
            output_ref=ref,
            items_count=1,
            emitted_ports=[inp.port],
        )

    @activity.defn
    @run_error_boundary
    async def persist_crew_node_output(self, inp: PersistCrewNodeOutputInput) -> StepResult:
        """P4.10b: a crew-as-node child's final answer, persisted as the crew
        node's "main" output — one text Item, the same shape any node emits,
        so downstream input loading and `$node()` reads stay uniform. The
        child's own delegation/usage steps already ledgered under the shared
        run (prefixed), so no usage is re-recorded here."""
        ref = self._output_key(inp.run, inp.node_id)
        # P14 T6: attach any binary the crew's tools produced (refs only, §6.2)
        # so a downstream Save Asset can persist it; None when the crew emitted
        # no binary, preserving the prior text-only item shape.
        binary = (
            {name: b.model_dump(mode="json") for name, b in inp.binary.items()}
            if inp.binary
            else None
        )
        # CE14: a crew with an `output_schema` answered with an object, and
        # its fields are the item — what `$json["field"]` downstream reads.
        payload = inp.structured if inp.structured is not None else {"answer": inp.answer}
        item = {"json": payload, "binary": binary}
        await self._store().put_json(ref, {"main": [item]})
        definition = await self._definition(inp.run)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type="tamtree.crew",
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="succeeded",
                output_ref=ref,
                # S2: a crew node's answer is one item on `main`, whatever the
                # child crew did internally — its own steps are rows of their
                # own under this node's prefix and carry their own counts.
                items_out=1,
                ports={"main": 1},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=1,
            emitted_ports=["main"],
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
        )

    @activity.defn
    @run_error_boundary
    async def stage_crew_input(self, inp: StageCrewInput) -> CrewStage:
        """P4.10b: stage a crew node's upstream items as the child crew's
        trigger doc, so the crew opens on the data the pipeline computed for
        it instead of an empty conversation.

        The crew branch of `_run_crew_child` had no counterpart to
        `stage_subflow_input`: it started the child from run coordinates
        alone. An agent told (by its own instructions) to expect an input item
        got none, so its only moves were to hallucinate a source or call
        `request_human_input` — which in a pipeline parks the run somewhere
        nobody can answer it.

        Written under the node's step prefix, the same namespacing every other
        nested child uses, so at-least-once retries overwrite one doc and
        sibling crew nodes never collide.

        SEC5: also reports whether the run came in on an external channel, so
        the child crew gates side-effecting tools on approval. The trigger's
        data is the crew's opening message; a webhook body is someone else's
        text.
        """
        definition = await self._definition(inp.run)
        manifests = await self._manifests(inp.run.workspace_id)
        items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
            "main", []
        )
        prefix = f"{inp.run.step_prefix}{inp.node_id}."
        await self._store().put_json(
            nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, prefix),
            {"main": [item.model_dump(mode="json", by_alias=True) for item in items]},
        )
        # Open the node's step row here too. A crew node wrote nothing until it
        # *finished*, so for its whole (often long) life the run tree simply
        # stopped at the step before it — the run looked stalled at exactly the
        # moment the crew was the only thing working. This is also the only
        # place that knows the node's real `step_index`: the child crew carries
        # the crew flow's coordinates, not the parent pipeline's ordering.
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="running",
                items_in=len(items),
            )
        )
        origin = (
            None
            if self._ctx.runs is None
            else await self._ctx.runs.run_origin(inp.run.workspace_id, inp.run.run_id)
        )
        return CrewStage(untrusted_channel=untrusted_trigger(origin))

    @activity.defn
    @run_error_boundary
    async def stage_subflow_input(self, inp: StageSubflowInput) -> SubflowStage:
        """P9.2: validate + stage one Execute Sub-workflow step. Assembles the
        node's input items, enforces the child trigger's `input_schema`
        contract, and writes the items as the child's trigger doc under the
        node's step prefix. Contract violations come back as `SubflowStage.
        error` so the node fails through its on_error matrix without ever
        starting the child."""
        definition = await self._definition(inp.run)
        manifests = await self._manifests(inp.run.workspace_id)
        items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
            "main", []
        )
        child = await self._flows().load(inp.run.workspace_id, inp.flow_id, inp.flow_version)
        if child.flow_type != "pipeline":
            return SubflowStage(error=f"flow {inp.flow_id!r} is a crew — use a Crew step to run it")
        trigger = next(
            (node for node in child.nodes if node.type in SUBWORKFLOW_TRIGGER_TYPES), None
        )
        if trigger is None:
            return SubflowStage(
                error=(
                    f"flow {inp.flow_id!r} has no Sub-workflow Trigger, so it cannot run as a step"
                )
            )
        error = _check_input_contract(trigger.params.get("input_schema"), items)
        if error is not None:
            return SubflowStage(error=error)
        prefix = f"{inp.run.step_prefix}{inp.node_id}."
        await self._store().put_json(
            nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, prefix),
            {"main": [item.model_dump(mode="json", by_alias=True) for item in items]},
        )
        return SubflowStage()

    @activity.defn
    @run_error_boundary
    async def persist_subflow_node_output(self, inp: PersistSubflowNodeOutputInput) -> StepResult:
        """P9.2: after a sub-workflow child completes, persist the child's
        result — the "main" items of the last node (in stored order) that
        produced an output doc under the node's prefix — as this node's own
        output doc (the `collect_pipeline_call` rule). The child's steps
        already ledgered under the shared run (prefixed), so no usage is
        re-recorded here."""
        prefix = f"{inp.run.step_prefix}{inp.node_id}."
        child = await self._flows().load(inp.run.workspace_id, inp.flow_id, inp.flow_version)
        output = _child_output(
            [
                (
                    node_id,
                    await self._store().get_json(
                        step_output_key(inp.run.workspace_id, inp.run.run_id, prefix + node_id)
                    ),
                )
                for node_id in reversed(child.nodes_in_order)
            ],
            _trigger_ids(child),
        )
        ref = self._output_key(inp.run, inp.node_id)
        await self._store().put_json(ref, {"main": output})
        definition = await self._definition(inp.run)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type="tamtree.subworkflow",
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="succeeded",
                output_ref=ref,
                # S2: what the child flow handed back. The sub-flow's own steps
                # are separate rows under this node's prefix, so the tree can
                # show both this one number and the whole story behind it.
                items_out=len(output),
                ports={"main": len(output)},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=len(output),
            emitted_ports=["main"] if output else [],
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
        )

    def _loop_pass_id(self, node_id: str, iteration: int) -> str:
        """The pseudo-node id a pass's output is stored under. A colon, never a
        dot (D-L5): `MAX_NESTING_DEPTH` counts dots in a step prefix, so a
        500-pass loop must still charge exactly one nesting level. The colon is
        therefore load-bearing in object keys — `stores._KEY_SEGMENT` (and its
        S3 mirror) must keep accepting it; `_LOOP_ID_RE` in `graph.py` forbids
        `:` in a loop node's own id, so `{node}:{k}` can never be ambiguous."""
        return f"{node_id}:{iteration}"

    async def _loop_pass_items(self, run: RunInput, node_id: str, iteration: int) -> list[Item]:
        doc = await self._store().get_json(
            self._output_key(run, self._loop_pass_id(node_id, iteration))
        )
        if not isinstance(doc, dict):
            return []
        return [Item.model_validate(raw) for raw in doc.get("main", [])]

    @activity.defn
    @run_error_boundary
    async def stage_loop_iteration(self, inp: StageLoopIterationInput) -> LoopStage:
        """§WS2 Loop: assemble and stage one pass's input.

        `for_each` slices the loop node's own input items — re-loaded every
        pass rather than carried through history, which is both cheaper and
        deterministic, since output docs are immutable once written. An empty
        slice means the items ran out: `exhausted`, not an error.

        `while` feeds pass k-1's collected output in as pass k's input (the
        loop-carried value); pass 0 starts from the node's own inputs like
        `for_each` does.

        Either way the batch is checked against the body trigger's
        `input_schema` before the child starts, so a contract violation fails
        the node through its on_error matrix with nothing half-run.

        Pass 0 of a `for_each` also reports `total_items` — the length of the
        node's whole input, which this activity has already loaded to slice it.
        The count rides back on the existing return rather than a preflight
        activity of its own: an extra workflow command would break Temporal
        replay for every loop already in flight."""
        child = await self._flows().load(inp.run.workspace_id, inp.flow_id, inp.flow_version)
        if child.flow_type != "pipeline":
            return LoopStage(error=f"flow {inp.flow_id!r} is a crew — a loop body must be a flow")
        trigger = next(
            (node for node in child.nodes if node.type in SUBWORKFLOW_TRIGGER_TYPES), None
        )
        if trigger is None:
            return LoopStage(
                error=(
                    f"flow {inp.flow_id!r} has no Sub-workflow Trigger, so it cannot"
                    " run as a loop body"
                )
            )
        # None on every path but pass 0 of a `for_each` — a `while` has no list
        # to count, and later `for_each` passes would only re-report what pass 0
        # already settled.
        total_items: int | None = None
        if inp.mode == "while" and inp.iteration > 0:
            items = await self._loop_pass_items(inp.run, inp.node_id, inp.iteration - 1)
        else:
            definition = await self._definition(inp.run)
            manifests = await self._manifests(inp.run.workspace_id)
            items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
                "main", []
            )
            if inp.mode == "for_each":
                if inp.iteration == 0:
                    total_items = len(items)
                start = inp.iteration * inp.batch_size
                items = items[start : start + inp.batch_size]
                if not items:
                    return LoopStage(exhausted=True, total_items=total_items)
        error = _check_input_contract(trigger.params.get("input_schema"), items)
        if error is not None:
            return LoopStage(error=error, contract_violation=True, total_items=total_items)
        prefix = f"{inp.run.step_prefix}{self._loop_pass_id(inp.node_id, inp.iteration)}."
        await self._store().put_json(
            nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, prefix),
            {"main": [item.model_dump(mode="json", by_alias=True) for item in items]},
        )
        return LoopStage(total_items=total_items)

    @activity.defn
    @run_error_boundary
    async def collect_loop_iteration(self, inp: CollectLoopIterationInput) -> LoopCollected:
        """§WS2 Loop: persist one finished pass under its `{node}:{k}` pseudo
        id, by the same "last node in stored order with a main output" rule
        `persist_subflow_node_output` uses. No StepRecord is written here — the
        loop node gets exactly one, in `finalize_loop_output`, so a 200-pass
        loop is one step in the run's timeline and not two hundred (the passes'
        own inner steps are already there, prefixed)."""
        prefix = f"{inp.run.step_prefix}{self._loop_pass_id(inp.node_id, inp.iteration)}."
        child = await self._flows().load(inp.run.workspace_id, inp.flow_id, inp.flow_version)
        docs = [
            (
                node_id,
                await self._store().get_json(
                    step_output_key(inp.run.workspace_id, inp.run.run_id, prefix + node_id)
                ),
            )
            for node_id in reversed(child.nodes_in_order)
        ]
        output = _child_output(docs, _trigger_ids(child))
        status, message = _returned_outcome(output)
        ref = self._output_key(inp.run, self._loop_pass_id(inp.node_id, inp.iteration))
        await self._store().put_json(ref, {"main": output})
        return LoopCollected(
            items_count=len(output), output_ref=ref, status=status, message=message
        )

    @activity.defn
    @run_error_boundary
    async def evaluate_loop_condition(self, inp: EvaluateLoopConditionInput) -> bool:
        """§WS2 Loop, D-L4: does a `while` loop go round again?

        Resolved here and not in workflow code, which has no evaluator — the
        Phase 6 D-V3 trap. The scope is deliberately narrow: `$json` is the
        first item the pass emitted (an empty item when it emitted none) and
        `$vars` is the run's snapshot, so the only thing that can change
        between passes is what the body produced. A malformed expression is an
        authoring error, not a runtime condition, so it fails non-retryably
        naming the node rather than burning the retry budget."""
        items = await self._loop_pass_items(inp.run, inp.node_id, inp.iteration)
        scope = ExpressionScope(
            item=items[0] if items else Item(),
            workflow_id=inp.run.flow_id,
            execution_id=inp.run.run_id,
            variables=inp.variables,
        )
        try:
            # `resolve_string`, not `evaluate`: the stored param is a `{{ }}`
            # expression exactly as If and Filter take one, so an author writes
            # the same thing here as everywhere else on the canvas.
            return bool(resolve_string(inp.condition, scope))
        except ExpressionError as error:
            raise ApplicationError(
                f"loop node {inp.node_id!r} has a condition that could not be read: {error}",
                non_retryable=True,
            ) from error

    @activity.defn
    @run_error_boundary
    async def finalize_loop_output(self, inp: FinalizeLoopOutputInput) -> StepResult:
        """§WS2 Loop: the passes are done — assemble the loop node's own output
        doc and record its single step.

        `for_each` concatenates every pass's items in iteration order;
        `while` takes the last pass only, because the loop is a fold and
        concatenating would emit the loop-carried value once per round. Zero
        items on "main" emits nothing, so a loop over an empty list prunes its
        downstream exactly as an empty node output does anywhere else."""
        main: list[Any] = []
        if inp.mode == "while":
            if inp.iterations > 0:
                doc = await self._store().get_json(
                    self._output_key(inp.run, self._loop_pass_id(inp.node_id, inp.iterations - 1))
                )
                main = list(doc["main"]) if isinstance(doc, dict) else []
        else:
            skipped = {failure.iteration for failure in inp.failures}
            for iteration in range(inp.iterations):
                if iteration in skipped:
                    continue
                doc = await self._store().get_json(
                    self._output_key(inp.run, self._loop_pass_id(inp.node_id, iteration))
                )
                if isinstance(doc, dict):
                    main.extend(doc.get("main", []))
        failed: list[Any] = []
        for failure in inp.failures:
            # The batch that failed, read back off the doc that was staged for
            # it — an author looking at the `failed` port needs to see *which*
            # items bounced, not only that something did.
            staged = await self._store().get_json(
                nested_trigger_input_key(
                    inp.run.workspace_id,
                    inp.run.run_id,
                    f"{inp.run.step_prefix}{self._loop_pass_id(inp.node_id, failure.iteration)}.",
                )
            )
            batch = staged.get("main", []) if isinstance(staged, dict) else []
            failed.append(
                {
                    "json": {
                        "error": failure.error,
                        "iteration": failure.iteration,
                        "items": [raw.get("json") for raw in batch],
                    },
                    "binary": None,
                }
            )
        status_items: list[Any] = []
        for record in inp.passes:
            # Both halves read back off the docs the pass already wrote, which
            # is what lets an author see the item that went in beside whatever
            # came out of it — the correlation neither `main` nor `failed` can
            # express on its own.
            staged = await self._store().get_json(
                nested_trigger_input_key(
                    inp.run.workspace_id,
                    inp.run.run_id,
                    f"{inp.run.step_prefix}{self._loop_pass_id(inp.node_id, record.iteration)}.",
                )
            )
            produced = await self._store().get_json(
                self._output_key(inp.run, self._loop_pass_id(inp.node_id, record.iteration))
            )
            status_items.append(
                {
                    "json": {
                        "iteration": record.iteration,
                        "status": record.status,
                        "message": record.message,
                        "error": record.error,
                        "input": [
                            raw.get("json")
                            for raw in (staged.get("main", []) if isinstance(staged, dict) else [])
                        ],
                        "output": [
                            raw.get("json")
                            for raw in (
                                produced.get("main", []) if isinstance(produced, dict) else []
                            )
                        ],
                        "items_out": (
                            len(produced.get("main", [])) if isinstance(produced, dict) else 0
                        ),
                        "duration_ms": record.duration_ms,
                    },
                    "binary": None,
                }
            )
        ref = self._output_key(inp.run, inp.node_id)
        await self._store().put_json(ref, {"main": main, "failed": failed, "status": status_items})
        definition = await self._definition(inp.run)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type="tamtree.loop",
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="succeeded",
                output_ref=ref,
                # S2: a loop collects onto two ports, and the split between them
                # is the answer to "did every pass work?" — `main: 48,
                # failed: 2` says more at a glance than the succeeded status
                # this row carries regardless.
                items_out=len(main) + len(failed),
                ports={"main": len(main), "failed": len(failed), "status": len(status_items)},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=len(main),
            emitted_ports=(
                (["main"] if main else [])
                + (["failed"] if failed else [])
                + (["status"] if status_items else [])
            ),
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
        )

    # -- §6.8 approval gate (Phase 4) ---------------------------------------

    def _approval_text(
        self, node: NodeInstance, param: str, fallback: str, scope: ExpressionScope
    ) -> str:
        """One of the gate's two author-written strings, with its `{{ }}`
        resolved. Unlike Wait's delay these run in an activity, so they *can*
        read the step's input — which is the whole point: "Approve the £{{
        $json['amount'] }} refund?" is the difference between a gate someone
        can decide and one they have to go and look up."""
        raw = node.params.get(param)
        if raw is None or str(raw).strip() == "":
            return fallback
        try:
            resolved = resolve_string(str(raw), scope)
        except ExpressionError as error:
            raise ApplicationError(
                f"approval node {node.id!r} has a {param!r} that could not be read: {error}",
                non_retryable=True,
            ) from error
        return "" if resolved is None else str(resolved)

    @staticmethod
    def _approval_attachments(items: list[Item], only: str) -> list[dict[str, Any]]:
        """The attachments a reviewer can look at before deciding (V4.3).

        Media only — video, audio and raster images — because those are what a
        browser plays inline and what a person can actually judge; SVG is left
        out since it is a document that can carry script, not a picture
        (SEC-E5). Bounded, so a gate over four hundred items does not publish
        four hundred refs: the first `_APPROVAL_PREVIEW_LIMIT`, in item order.
        `only` narrows it to one attachment name — the gate's `preview` param —
        for a step whose items also carry their sources (a render's clips).

        The server serves exactly these refs to the run's reviewers and records
        their ids on the decision, so what is listed here is also what the
        audit says was shown."""
        found: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            for name, ref in (item.binary or {}).items():
                if only and name != only:
                    continue
                mime = (ref.mime_type or "").lower()
                if not mime.startswith(("video/", "audio/", "image/")) or "svg" in mime:
                    continue
                found.append(
                    {
                        "binary_id": ref.id,
                        "attachment": name,
                        "item_index": index,
                        "mime_type": ref.mime_type,
                        "size_bytes": ref.size_bytes,
                        "file_name": ref.file_name,
                        "storage_key": ref.storage_key,
                    }
                )
                if len(found) >= _APPROVAL_PREVIEW_LIMIT:
                    return found
        return found

    async def _materialize_previews(
        self, run: RunInput, items: list[Item], attachments: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """ADR 0010: a listed attachment still outside Tamtree is fetched now,
        so the reviewer's player reads stored bytes as it does for any other
        (the server serves `storage_key` and nothing else). A reviewer about to
        watch it is a read; the rest of the run reuses the copy.

        One that cannot be fetched (an expired link, an unsigned source) is
        left out of the list rather than failing the gate: the decision's audit
        records what was shown, and a preview nobody could play was not."""
        refs = {ref.id: ref for item in items for ref in (item.binary or {}).values()}
        if not any(refs[entry["binary_id"]].source for entry in attachments):
            return attachments
        ws_store = WorkspaceObjectStore(self._store(), run.workspace_id)
        provider = self._credential_provider()
        client = SafeHttpClient(block_private=self._ctx.settings.egress_block_private)

        async def credential(credential_id: str) -> dict[str, str]:
            if provider is None:
                raise RuntimeError("credential provider is not configured on this worker")
            return await provider.get(run.workspace_id, credential_id, run_id=run.run_id)

        shown: list[dict[str, Any]] = []
        try:
            for entry in attachments:
                ref = refs[entry["binary_id"]]
                if ref.source is None:
                    shown.append(entry)
                    continue
                try:
                    stored = await materialize_binary(
                        ref,
                        workspace_id=run.workspace_id,
                        run_id=run.run_id,
                        store=ws_store,
                        http=lambda: cast(httpx.AsyncClient, client),
                        credential=credential,
                    )
                except Exception as error:  # a preview is best-effort
                    activity.logger.warning(
                        "approval preview %s not shown: %s", entry["binary_id"], error
                    )
                    continue
                shown.append({**entry, "storage_key": stored})
        finally:
            await client.aclose()
        return shown

    @activity.defn
    @run_error_boundary
    async def park_for_approval(self, inp: ParkForApprovalInput) -> ApprovalPark:
        """§6.8 in a pipeline: hold the run open for a person.

        Writes the run's `awaiting_human` status through the §6.2 validator,
        records the node's `running` step row so the gate is visible in the
        timeline while it waits, and publishes the §17.4 `awaiting_human` event
        the run detail renders its banner from. The workflow does the waiting;
        this only makes the wait legible."""
        if inp.run.nested:
            # A decision is signalled to one workflow, addressed by the run id
            # (`run-{run_id}`). A sub-workflow or loop-body child is a different
            # execution under the same run, which that address cannot reach — so
            # a gate down there would park until its timeout with no way for
            # anyone to answer it. Refusing is the honest failure.
            raise ApplicationError(
                f"approval node {inp.node_id!r} runs inside a sub-workflow or loop body;"
                " an approval can only be answered in the flow the run started from",
                non_retryable=True,
            )
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        manifests = await self._manifests(inp.run.workspace_id)
        items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
            "main", []
        )
        scope = ExpressionScope(
            item=items[0] if items else Item(),
            workflow_id=inp.run.flow_id,
            execution_id=inp.run.run_id,
            params=node.params,
            variables=inp.variables,
        )
        title = self._approval_text(node, "title", "Approval needed", scope)
        message = self._approval_text(node, "message", "", scope)
        subject = self._approval_text(node, "subject", "", scope)[:_APPROVAL_SUBJECT_MAX]
        attachments = self._approval_attachments(
            items, self._approval_text(node, "preview", "", scope).strip()
        )
        attachments = await self._materialize_previews(inp.run, items, attachments)
        if self._ctx.runs is not None:
            await self._ctx.runs.transition_run(
                inp.run.workspace_id, inp.run.run_id, "awaiting_human"
            )
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="running",
            )
        )
        await self._publish(
            AwaitingHumanEvent(
                run_id=inp.run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                kind="approval",
                prompt=title,
                # `node_id` is what a decision must name; `workflow_id` is the
                # execution it must be signalled to. Both ride the payload
                # rather than new event fields — the type is shared with the
                # crew surface, which needs neither.
                payload={
                    "node_id": inp.node_id,
                    "step_id": self._step_id(inp.run, inp.node_id),
                    "message": message,
                    "workflow_id": inp.workflow_id,
                    "items_count": len(items),
                    # V4.3: what is being approved, in the reviewer's words
                    # (a digest, an amount), and the media they can inspect.
                    # Both are recorded on the decision's audit row.
                    "subject": subject,
                    "attachments": attachments,
                    # Engine API C1: when silence decides, and which way. The
                    # approvals inbox reads these from the park instead of
                    # re-deriving the node's params (0 = waits forever).
                    "timeout_s": _approval_timeout_s(node),
                    "on_timeout": _approval_on_timeout(node),
                },
            ),
            workspace_id=inp.run.workspace_id,
        )
        return ApprovalPark(title=title, message=message)

    @activity.defn
    @run_error_boundary
    async def resume_from_approval(self, inp: ResumeFromApprovalInput) -> StepResult:
        """§6.8 in a pipeline: the decision landed — put the run back to
        `running` and persist the gate's output.

        The items go out unchanged on `approved` or `rejected`, each carrying
        `_approval` (the same underscore convention the check node uses): a
        downstream step reads exactly the data it would have read without the
        gate, and can still say who cleared it. Only one port is written, so the
        other branch prunes by the same rule If and Switch rely on."""
        port = "approved" if inp.decision == "approve" else "rejected"
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        manifests = await self._manifests(inp.run.workspace_id)
        items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
            "main", []
        )
        stamp = {
            "decision": inp.decision,
            "message": inp.message,
            "decided_by": inp.decided_by,
            "decided_at": datetime.now(UTC).isoformat(),
            "timed_out": inp.timed_out,
            "title": inp.title,
        }
        serialized: list[dict[str, Any]] = []
        for item in items:
            raw = item.model_dump(mode="json", by_alias=True)
            raw["json"] = dict(raw.get("json") or {}) | {"_approval": stamp}
            serialized.append(raw)
        ref = self._output_key(inp.run, inp.node_id)
        await self._store().put_json(ref, {port: serialized})
        if self._ctx.runs is not None:
            await self._ctx.runs.transition_run(inp.run.workspace_id, inp.run.run_id, "running")
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="succeeded",
                output_ref=ref,
                # S2: a gate passes its input through untouched onto exactly one
                # of its two ports, so the counts match and the port names which
                # way the decision went.
                items_in=len(items),
                items_out=len(serialized),
                ports={port: len(serialized)},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=len(serialized),
            emitted_ports=[port] if serialized else [],
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
        )

    @activity.defn
    @run_error_boundary
    async def create_error_run(self, inp: ErrorRunInput) -> TriggeredRun | None:
        """P9.2 error workflows: create the handler run for a failed
        top-level run and stage the error payload as its trigger items. The
        store guards the skips (unpublished/non-pipeline handler, budget,
        error-run cascade); None means no handler run starts. The payload doc
        write is idempotent (deterministic key, replayed run id)."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        start = await self._ctx.runs.create_error_run(
            inp.run.workspace_id,
            inp.error_flow_id,
            failed_run_id=inp.run.run_id,
            idempotency_key=f"errflow:{inp.run.run_id}",
        )
        if start is None:
            return None
        payload = {
            "error": {"message": inp.message, "node_id": inp.failed_node_id or ""},
            "run_id": inp.run.run_id,
            "flow_id": inp.run.flow_id,
            "flow_version": inp.run.flow_version,
        }
        await self._store().put_json(
            trigger_input_key(inp.run.workspace_id, start.run_id),
            {"main": [{"json": payload, "binary": None}]},
        )
        return start

    @activity.defn
    @run_error_boundary
    async def emit_output(self, inp: EmitOutputInput) -> None:
        """Deliver one run edge to the flow's callback (§6.5; engine API E1/E3).
        No configured deliverer (editor test runs, CLI) is a no-op.

        Runs inside `CallbackDeliveryWorkflow`, never inside the run's own
        workflow, so a slow receiver cannot hold the run up. The deliverer
        raises typed `ApplicationError`s: a refused destination is final, and
        a receiver that did not answer 2xx is retried."""
        if self._ctx.deliverer is None:
            return
        await self._ctx.deliverer.deliver(
            inp.run.run_id,
            inp.idempotency_key,
            DeliveryRequest(
                event=inp.event, workspace_id=inp.run.workspace_id, flow_id=inp.run.flow_id
            ),
        )

    @activity.defn
    @run_error_boundary
    async def release_record_claims(self, inp: FinalizeRunInput) -> int:
        """sheet-records: give back the records a failed or cancelled run took.

        Every Take next record step in the flow is asked, through its node's
        `release_claims`, with a context built from the step's own params and
        credentials — so the release reads and writes exactly what the claim
        did. A step that never ran holds nothing and lets go of nothing.

        Best effort by design: a source that is down must not stand between a
        failed run and its terminal row, and a claim not given back still runs
        out after its lease. So each step's failure is logged and skipped.
        """
        definition = await self._definition(inp.run)
        manifests = await self._manifests(inp.run.workspace_id)
        reason = inp.error.message if inp.error is not None else None
        released = 0
        for node in definition.nodes:
            manifest = manifests.get(node.type)
            impl = None if manifest is None else self._node_impl(node.type, manifest)
            release = getattr(impl, "release_claims", None)
            if release is None:
                continue
            ctx = _NodeExecutionContext(
                run=inp.run,
                node=node,
                inputs={"main": []},
                node_items={},
                store=WorkspaceObjectStore(self._store(), inp.run.workspace_id),
                credential_provider=self._credential_provider(),
                egress_block_private=self._ctx.settings.egress_block_private,
                record_sources=self._ctx.registry.record_sources(),
                public_url=self._ctx.settings.public_url,
            )
            try:
                released += await release(ctx, outcome=inp.status, error=reason)
            except Exception:
                activity.logger.warning(
                    "run %s: could not give back the records step %s took",
                    inp.run.run_id,
                    node.id,
                    exc_info=True,
                )
        return released

    async def _persist_run_answer(self, inp: FinalizeRunInput) -> str | None:
        """Chat run grouping A7: a succeeded crew turn's answer, written as
        the run's output in the item shape a crew node already emits
        (`persist_crew_node_output`), so `GET …/runs/{id}/output` and the
        conversation view read it like any run's. Keyed per run, so a retried
        finalize overwrites the same doc. `None` — and the run's output is
        assembled from its steps as before — when there is no answer."""
        if inp.status != "succeeded" or (inp.answer is None and inp.structured is None):
            return None
        if self._ctx.object_store is None:
            return None
        ref = self._output_key(inp.run, CREW_ANSWER_NODE_ID)
        payload: dict[str, Any] = (
            inp.structured if inp.structured is not None else {"answer": inp.answer}
        )
        if inp.structured is None and inp.citations:
            # 5.7: the answer's sources, kept with it. Without the passage
            # text: this doc is what `/v1/runs/{id}/output` serves.
            payload["citations"] = [
                {key: value for key, value in citation.items() if key != "text"}
                for citation in inp.citations
            ]
        await self._store().put_json(ref, {"main": [{"json": payload}]})
        return ref

    @activity.defn
    @run_error_boundary
    async def finalize_run(self, inp: FinalizeRunInput) -> RunOutput:
        """Terminal bookkeeping (§6.2): the worker writes the terminal
        status (single writer), emits the §17.4 terminal event, and starts
        the stream's post-terminal TTL. Idempotent under retries.

        P4.10 nesting: a nested pipeline-as-tool call shares the parent run
        row and stream, so it records no terminal status, event, or audit —
        the parent owns the run's lifecycle. It still returns the outcome so
        the calling crew workflow can propagate a budget cancel."""
        if inp.run.nested:
            return RunOutput(
                run_id=inp.run.run_id,
                status=inp.status,
                failed_node_id=inp.failed_node_id,
                error=inp.message,
                run_error=inp.error,
            )
        error: dict[str, str] | None = None
        if inp.error is not None:
            # T2.2: the whole classified record lands in `runs.error` jsonb —
            # code, category, ref and coordinates, not just a sentence. The
            # `node_id` key keeps the shape existing readers expect.
            error = {
                key: str(value)
                for key, value in inp.error.model_dump(mode="json").items()
                if value is not None
            }
            error["node_id"] = inp.failed_node_id or inp.error.node_id or ""
        elif inp.status == "cancelled" and inp.cancel_reason:
            error = {"message": inp.cancel_reason, "node_id": inp.failed_node_id or ""}
        run_output_ref: str | None = None
        answer_ref = await self._persist_run_answer(inp)
        if self._ctx.runs is not None:
            run_output_ref = await self._ctx.runs.transition_run(
                inp.run.workspace_id,
                inp.run.run_id,
                inp.status,
                error=error,
                output_ref=answer_ref,
            )
        if inp.status == "cancelled" and inp.cancel_reason == "budget_exceeded":
            await self._audit_budget_kill(inp)
        if inp.status == "failed":
            await self._publish(
                RunFailedEvent(
                    run_id=inp.run.run_id,
                    seq=0,
                    ts=datetime.now(UTC),
                    # T3.1: the stream carries the same classified record the run
                    # row got, so a client watching the SSE and a client polling
                    # `GET /runs/{id}` converge on one truth rather than two
                    # paraphrases of it.
                    error_code=inp.error.code if inp.error else "platform.unexpected",
                    message=inp.message or "",
                    category=inp.error.category if inp.error else None,
                    ref=inp.error.ref if inp.error else None,
                    node_id=inp.failed_node_id or (inp.error.node_id if inp.error else None),
                    attempt=inp.error.attempt if inp.error else 1,
                    field=inp.error.field if inp.error else None,
                ),
                workspace_id=inp.run.workspace_id,
            )
        else:
            total_cost = 0.0
            if self._ctx.runs is not None:  # §6.5 record_usage: ledger rollup
                totals = await self._ctx.runs.usage_totals(inp.run.workspace_id, inp.run.run_id)
                total_cost = float(totals.total_cost_usd)
            await self._publish(
                RunCompleteEvent(
                    run_id=inp.run.run_id,
                    seq=0,
                    ts=datetime.now(UTC),
                    status=inp.status,
                    output_ref=run_output_ref,
                    duration_ms=0,
                    total_cost_usd=total_cost,
                ),
                workspace_id=inp.run.workspace_id,
            )
        if self._ctx.events is not None:
            await self._ctx.events.close_run(inp.run.run_id)
        return RunOutput(
            run_id=inp.run.run_id,
            status=inp.status,
            failed_node_id=inp.failed_node_id,
            error=inp.message,
            run_error=inp.error,
        )

    # -- input assembly (refs-not-payloads) ---------------------------------

    async def _load_output_items(self, run: RunInput, node_id: str, port: str) -> list[Item] | None:
        """One upstream node's items on one port; None when the node has no
        output doc (skipped/pruned/not yet run)."""
        doc = await self._store().get_json(self._output_key(run, node_id))
        if doc is None:
            return None
        return [Item.model_validate(raw) for raw in doc.get(port, [])]

    async def _load_inputs(
        self,
        run: RunInput,
        definition: FlowDefinition,
        manifests: dict[str, NodeManifest],
        node_id: str,
    ) -> dict[str, list[Item]]:
        """Assemble a node's inputs from its incoming data edges. Wait nodes
        never execute (§6.3 durable timer), so edges from a Wait node resolve
        transitively to the Wait's own upstream — Wait passes items through."""
        nodes = {node.id: node for node in definition.nodes}
        edges = data_edges(definition, manifests)
        incoming: dict[str, list[Item]] = {}

        async def source_items(from_node: str, from_port: str) -> list[Item]:
            items = await self._load_output_items(run, from_node, from_port)
            if items is not None:
                return items
            if nodes[from_node].type in WAIT_NODE_TYPES:
                # Wait nodes write no output doc (unless pinned, above):
                # resolve transitively to the Wait's own upstream.
                passed: list[Item] = []
                for edge in edges:
                    if edge.to_node == from_node:
                        passed.extend(await source_items(edge.from_node, edge.from_port))
                return passed
            return []

        for edge in edges:
            if edge.to_node != node_id:
                continue
            items = await source_items(edge.from_node, edge.from_port)
            incoming.setdefault(edge.to_port, []).extend(items)
        return incoming

    async def _load_node_items(
        self,
        run: RunInput,
        definition: FlowDefinition,
        manifests: dict[str, NodeManifest],
        node_id: str,
    ) -> dict[str, dict[str, list[Item]]]:
        """`$node("Name")` / `$node("Name", "port")` sources (§6.7): every other
        node's output that exists so far, keyed by node id and then by port.

        This reads *less* than it used to, not more: the stored doc has always
        been keyed by port, and the old version read the whole thing and then
        threw everything but `main` away. Still one `get_json` per node.

        Every port the node's manifest declares is seeded empty before the doc
        fills it, and that seeding is the whole point. A node that routes items
        drops its empty ports from the doc it writes, so from the doc alone a
        branch that received nothing and a branch that does not exist look
        identical — and they must not: the first resolves to `[]` and the second
        is a typo worth an error (`NodeAccessor`).

        The docs are fetched concurrently, at most `_NODE_ITEMS_FAN_OUT` at a
        time. The caller loads them only for a step that mentions `$node`.
        """
        others = [node for node in definition.nodes if node.id != node_id]
        gate = asyncio.Semaphore(_NODE_ITEMS_FAN_OUT)

        async def fetch(node: NodeInstance) -> Any:
            async with gate:
                return await self._store().get_json(self._output_key(run, node.id))

        docs = await asyncio.gather(*(fetch(node) for node in others))
        node_items: dict[str, dict[str, list[Item]]] = {}
        for node, doc in zip(others, docs, strict=True):
            if doc is None:
                continue  # skipped, pruned or not yet run: the node is not there
            manifest = manifests.get(node.type)
            ports: dict[str, list[Item]] = {
                port.name: [] for port in (manifest.outputs if manifest else [])
            }
            for port_name, raw_items in doc.items():
                if isinstance(raw_items, list):
                    ports[port_name] = [Item.model_validate(raw) for raw in raw_items]
            node_items[node.id] = ports
        return node_items


class _DeclarativeNode:
    """A workspace declarative node, wearing the `Node` protocol's clothes (H6).

    The whole design of the declarative tier is that nothing downstream of the
    resolution point knows which tier answered, and this is where that is paid
    for on the canvas: it exposes `manifest` + `execute(ctx)`, so `_execute_step`
    plans it, guards it, records it and prices it through exactly the code path a
    registry node takes. There is no declarative branch in the step machinery,
    and that is the property worth keeping.

    Everything it needs comes off the context the step already built — params
    (expression-resolved), the bound credential, the input items, and the
    egress-policed client. The gate does the one thing this side of the §20.2
    rule-4 boundary cannot: interpret the spec.
    """

    def __init__(self, gate: "DeclarativeNodeGate", manifest: NodeManifest) -> None:
        self.manifest = manifest
        self._gate = gate

    async def execute(self, ctx: Any) -> dict[str, list[Item]]:
        params = {param.name: ctx.param(param.name) for param in self.manifest.params}
        credential = await self._credential(ctx)
        records = await self._gate.run_node_operation(
            ctx.workspace_id,
            self.manifest.name,
            params=params,
            credential=credential,
            items=[item.json_ for item in ctx.input_items("main")],
            # The step's own client, so the workspace egress policy applies
            # exactly as it does to the code-tier node beside it (BC-F). In
            # production this *is* a SafeHttpClient — `ctx.http()` widens the
            # return type for the §17.3 surface, and this narrows it back.
            http=cast(SafeHttpClient, ctx.http()),
        )
        return {"main": [Item(json=record) for record in records]}

    async def _credential(self, ctx: Any) -> dict[str, str] | None:
        """The one credential the operation's `auth` draws from, if any.

        One, not a list: `HttpAuthSpec` names a single credential field set, so a
        second declared requirement would have nowhere to go. An *optional*
        requirement with nothing bound resolves to `None` and the runtime refuses
        the request itself if the spec actually authenticates — the same refusal
        a declarative knowledge source gives, and for the same reason: a silently
        unauthenticated request produces a 401 the author works backwards from."""
        requirement = next(iter(self.manifest.credentials), None)
        if requirement is None:
            return None
        try:
            return cast(dict[str, str], await ctx.credential(requirement.type))
        except KeyError:
            if requirement.required:
                raise
            return None


class _ResolvingAssetStore:
    """The node's `ctx.assets`, which reads a `BinaryRef` through `get_binary`.

    The asset store reads a ref's `storage_key` itself, which finds nothing for
    a ref whose bytes are still outside Tamtree (ADR 0010). Saving one fetches
    it the way any other read does, then hands the store the bytes. Everything
    else is the store's own."""

    def __init__(self, inner: AssetStore, read: Callable[[BinaryRef], Awaitable[bytes]]) -> None:
        self._inner = inner
        self._read = read

    async def save(self, *, data: bytes | BinaryRef, **kwargs: Any) -> Any:
        if isinstance(data, BinaryRef) and data.source is not None:
            data = await self._read(data)
        return await self._inner.save(data=data, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _NodeExecutionContext:
    """§17.3 context bound to one `run_node` invocation. `ctx.param` resolves
    `{{ }}` expressions (§6.7) against the first input item, or per-item when
    one is given (§6.6). Credentials (P3) are not wired yet and fail loudly;
    `http()` returns SafeHttpClient (SEC-C1); credentials resolve via the
    envelope ``CredentialProvider`` registered at worker boot (P5.2)."""

    def __init__(
        self,
        *,
        run: RunInput,
        node: NodeInstance,
        inputs: dict[str, list[Item]],
        node_items: dict[str, dict[str, list[Item]]],
        store: ObjectStore,
        models: ModelResolver | None = None,
        agents: AgentSource | None = None,
        skills: SkillSource | None = None,
        tool_runtime: ToolRuntime | None = None,
        publish: Callable[["RunEvent"], Awaitable[None]] | None = None,
        credential_provider: CredentialProvider | None = None,
        assets: AssetStore | None = None,
        retriever: Retriever | None = None,
        indexer: Indexer | None = None,
        egress_block_private: bool = False,
        egress_allowlist: list[str] | None = None,
        variables: dict[str, Any] | None = None,
        detectors: "Mapping[str, GuardrailDetector] | None" = None,
        guardrails: "GuardrailGateway | None" = None,
        function_providers: "Mapping[str, FunctionProvider] | None" = None,
        record_sources: "Mapping[str, RecordSource] | None" = None,
        public_url: str = "",
        resume_tokens: "ResumeTokenStore | None" = None,
        max_suspend_s: float = 7 * 24 * 3600,
        digests: DigestHandle | None = None,
        state: dict[str, Any] | None = None,
        resume_urls: Mapping[str, str] | None = None,
        dry_run: bool = False,
    ) -> None:
        self.run_id = run.run_id
        self.node_id = node.id
        self.workspace_id = run.workspace_id
        self.logger = logging.getLogger(f"tamtree.run.{run.run_id}.{node.id}")
        self.events: list[RunEvent] = []
        self.usage: list[dict[str, Any]] = []  # §17.3 report_usage records (P4.9)
        # D16 (F): what the node's authored code printed, in order. Drained
        # onto the step row by `_execute_step`, on the failure path too.
        # `None` until a node reports, so a Set node's row records "never
        # captured" rather than a measured "it printed nothing" — the two are
        # different facts and the run view renders them differently.
        self.logs: list[str] | None = None
        # Step Workbench 1.4/1.5: what `report_sent` was handed (raw; redacted
        # on the way out by `sent_record`), every credential value this step
        # was handed (what the redaction looks for), and whether the guard
        # asked this step to dry-run.
        self._sent: dict[str, Any] | None = None
        self._secrets: set[str] = set()
        self._dry_run = dry_run
        # 2.8.0 (B2): what the step found about its input, as data. Same
        # `None`-until-reported rule as `logs`, and drained the same way.
        self.findings: list[dict[str, Any]] | None = None
        # §6.7 `$vars` (D-V4): `variable_updates` is the write buffer this step
        # fills through `set_variable`; `_variables` is the read-only snapshot
        # expressions resolve against, fixed at dispatch (D-V5).
        self.variable_updates: dict[str, Any] = {}
        self._variables = dict(variables or {})
        self._run = run
        self._node = node
        self._inputs = inputs
        self._node_items = node_items
        self._store = store
        self._models = models
        self._agents = agents
        self._skills = skills
        self._tool_runtime = tool_runtime
        self._publish = publish
        self._credential_provider = credential_provider
        self._assets = assets
        self._retriever = retriever
        self._indexer = indexer
        self._egress_block_private = egress_block_private
        self._egress_allowlist = list(egress_allowlist or [])
        self._function_providers = dict(function_providers or {})
        self._record_sources = dict(record_sources or {})
        self._public_url = public_url.rstrip("/")
        # §17.13 step suspension. `prepared_tokens` is every token this step
        # minted, so the activity can revoke them if the step fails after
        # preparing (§5.2 step 4); `_state` is what `state()` answers inside a
        # node's `resume`/`poll`.
        self._resume_tokens = resume_tokens
        self._max_suspend_s = max_suspend_s
        self._digests = digests
        self._state = dict(state or {})
        self._resume_urls = dict(resume_urls or {})
        self.prepared_tokens: list[str] = []
        self._http: SafeHttpClient | None = None
        # Monotonic across this node's whole batch, so two identical
        # side-effecting calls the agent genuinely meant to make both run
        # (see `_tool_idempotency_key`).
        self._tool_calls = 0
        # WS4: the detectors a `Check` node names. They arrive through
        # `RuntimeContext.registry` only — this module knows no detector names
        # (§6.5). The read side of knowledge is `self._retriever`, bound above.
        self._detectors = dict(detectors or {})
        self._guardrails = guardrails
        self._judge_fn: Any | None = None
        self._judge_resolved = False

    def input_items(self, port: str = "main") -> list[Item]:
        return list(self._inputs.get(port, []))

    def replace_inputs(self, inputs: dict[str, list[Item]]) -> None:
        """P7.1 guardrail in-pass: swap in the checked (possibly redacted)
        items before the node executes. Same-module seam — not part of the
        §17.3 node-facing surface."""
        self._inputs = inputs

    def param(self, name: str, item: Item | None = None) -> Any:
        main = self._inputs.get("main", [])
        if item is not None:
            target = item
            index = next((i for i, candidate in enumerate(main) if candidate is item), 0)
        else:
            target = main[0] if main else Item()
            index = 0
        scope = ExpressionScope(
            item=target,
            item_index=index,
            node_items=self._node_items,
            workflow_id=self._run.flow_id,
            execution_id=self._run.run_id,
            resume_urls=self._resume_urls,
            params=self._node.params,
            variables=self._variables,
        )
        try:
            return resolve(self._node.params.get(name), scope)
        except ExpressionError as error:
            # The evaluator knows which expression failed; only the caller knows
            # which parameter carried it. Attaching it here is the difference
            # between "$json['data'] is empty" and "the 'url' parameter: …" —
            # the latter tells the author which field to open. Prefixed, not
            # overwritten: `resolve` has already recorded the path within a
            # container param, so a Set node's map lands on `fields.oops`.
            error.field = name if error.field is None else f"{name}.{error.field}"
            raise

    async def credential(self, type_: str) -> dict[str, str]:
        credential_id = self._node.credentials.get(type_)
        if not credential_id:
            raise KeyError(f"no credential bound for type {type_!r}")
        if self._credential_provider is None:
            raise RuntimeError("credential provider is not configured on this worker")
        # run_id keys the SEC-H1 decrypt-access audit row to this run.
        values = await self._credential_provider.get(
            self.workspace_id, credential_id, run_id=self.run_id
        )
        self._secrets.update(v for v in values.values() if isinstance(v, str))
        return values

    async def refresh_credential(
        self, type_: str, rejected: dict[str, str]
    ) -> dict[str, str] | None:
        credential_id = self._node.credentials.get(type_)
        if not credential_id:
            raise KeyError(f"no credential bound for type {type_!r}")
        # Optional on a provider (2.5.0): one that cannot write tokens back
        # has nothing newer to give, and the node asks for a reconnect.
        refresh = getattr(self._credential_provider, "refresh", None)
        if refresh is None:
            return None
        result: dict[str, str] | None = await refresh(
            self.workspace_id, credential_id, rejected=rejected, run_id=self.run_id
        )
        if result:
            self._secrets.update(v for v in result.values() if isinstance(v, str))
        return result

    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = SafeHttpClient(
                block_private=self._egress_block_private,
                egress_allowlist=self._egress_allowlist,
                dry_run=self._dry_run,
            )
        return cast(httpx.AsyncClient, self._http)

    async def validate_egress(self, host: str, port: int = 0) -> None:
        await check_egress_host(
            host,
            port or 443,
            block_private=self._egress_block_private,
            egress_allowlist=self._egress_allowlist,
        )

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef:
        binary_id = str(uuid7())
        # AD2.1: under the run's folder, so a parked run keeps its scratch.
        key = run_scratch_key(self.workspace_id, self.run_id, binary_id)
        await self._store.put_bytes(key, data)
        return BinaryRef(
            id=binary_id,
            file_name=file_name,
            mime_type=mime_type,
            size_bytes=len(data),
            storage_key=key,
        )

    async def get_binary(self, ref: BinaryRef) -> bytes:
        # ADR 0010: a ref with a signed `source` is fetched on its first read
        # and kept in this run's scratch; any other ref reads as it always has.
        return await resolve_binary(
            ref,
            workspace_id=self.workspace_id,
            run_id=self.run_id,
            store=self._store,
            http=self.http,
            credential=self._credential_by_id,
        )

    async def binary_url(self, ref: BinaryRef, *, expires_s: int = 900) -> EnvelopeBinary:
        return await binary_link(
            ref,
            workspace_id=self.workspace_id,
            run_id=self.run_id,
            store=self._store,
            credential=self._credential_by_id,
            expires_s=expires_s,
        )

    async def _credential_by_id(self, credential_id: str) -> dict[str, str]:
        """A connection of this run's workspace, by id: what an S3 source names.
        The provider scopes the read to the workspace, and `run_id` keys the
        SEC-H1 decrypt-audit row as `credential()` does."""
        if self._credential_provider is None:
            raise RuntimeError("credential provider is not configured on this worker")
        return await self._credential_provider.get(
            self.workspace_id, credential_id, run_id=self.run_id
        )

    @property
    def assets(self) -> AssetStore:
        """§17.3 Asset Library seam. Unavailable on workers booted without a DB
        handle (in-memory/dev) — the `Save/Load/List Asset` nodes need it, so
        fail loudly rather than silently drop writes."""
        if self._assets is None:
            raise RuntimeError("asset store is not configured on this worker")
        return cast(AssetStore, _ResolvingAssetStore(self._assets, self.get_binary))

    @property
    def digests(self) -> DigestHandle:
        """Digest: the Add to Digest step's way in. First-party only — not on
        the plugin-SDK Protocol (DG0 §2). Unavailable on a worker booted
        without a digest store, and raising is right: an add that silently
        stored nothing would lose the item."""
        if self._digests is None:
            raise worker_misconfigured("a digest store")
        return self._digests

    def knowledge(self) -> Retriever:
        """§17.5 knowledge-retrieval seam (P2.1). Unavailable on a worker booted
        without one (the CLI local runner, goldens), and raising is the point:
        a `knowledge_search` node that silently retrieved nothing would be
        indistinguishable from an empty knowledge base, which is the single most
        misleading failure this node could have."""
        if self._retriever is None:
            raise RuntimeError(
                "knowledge is not available in this runtime"
                " (no retriever is configured on this worker)"
            )
        return self._retriever

    def indexing(self) -> Indexer:
        """§17.5 knowledge-indexing seam (P9.1). Absent on a worker booted
        without one, and raising for the mirror of `knowledge()`'s reason: an
        upsert that quietly indexed nothing reports success, and the knowledge
        base looks empty for reasons nobody can trace back to this step."""
        if self._indexer is None:
            raise RuntimeError(
                "indexing is not available in this runtime"
                " (no indexer is configured on this worker)"
            )
        return self._indexer

    async def emit_event(self, event: "RunEvent") -> None:
        """Live fan-out (P4.2): token deltas and node events reach the §6.10
        publisher while the step is still running — that is what makes chat
        streaming stream. The buffer stays for tests and post-hoc reads."""
        self.events.append(event)
        if self._publish is not None:
            await self._publish(event)

    def report_usage(
        self,
        *,
        tokens_in: int,
        tokens_out: int,
        provider: str = "",
        model: str = "",
        cost_usd: Decimal | None = None,
    ) -> None:
        """§17.3 (P4.9): buffer the node's token counts; `_execute_step`
        prices them and writes the step's `usage_ledger` row — deliberately
        not the event stream, which may be disabled.

        One record per model call, not per step: `cost_usd` (T6) is what the
        provider says *that call* cost, and a per-call figure cannot be
        multiplied out of a step's token total."""
        self.usage.append(
            {
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "provider": provider,
                "model": model,
                "cost_usd": cost_usd,
            }
        )

    def function_provider(self, name: str) -> FunctionProvider | None:
        return self._function_providers.get(name)

    def record_source(self, name: str) -> RecordSource | None:
        return self._record_sources.get(name)

    def run_url(self) -> str | None:
        return f"{self._public_url}/runs/{self.run_id}" if self._public_url else None

    def run_mode(self) -> Literal["live", "test"]:
        """§17.13: `"test"` for an editor draft run (`flow_version` 0, the
        test-run route's marker) or a simulated one, else `"live"`. A published
        child flow nested in a draft run answers `"live"`: it is the published
        version running, and the flag follows the definition, not the trigger."""
        return "test" if self._run.flow_version == 0 or self._run.simulate else "live"

    async def prepare_resume(
        self, *, max_wait_s: float, signing_connection: str | None = None
    ) -> ResumeHandle:
        """§17.13: mint this step's resume token. The signal target is fixed
        now, from `activity.info()`, because the callback can arrive before the
        activity returns — and a step in a loop or sub-flow runs in a child
        workflow, not `run-{run_id}` (review R5). A longer ask than the
        deployment allows is capped, not refused: save already refused it, so
        reaching here means the ceiling moved under a published flow."""
        if _EPHEMERAL_RECORDS.get() is not None:
            raise StepNeedsRealRun(_NEEDS_REAL_RUN)
        if self._resume_tokens is None:
            raise worker_misconfigured("a resume-token store")
        if max_wait_s <= 0:
            raise NodeConfigurationError("max_wait_s must be greater than zero")
        wait_s = min(max_wait_s, self._max_suspend_s)
        # Outside an activity (a direct call in a test) there is no workflow to
        # signal, and an empty target makes a stray callback fail loudly.
        info = activity.info() if activity.in_activity() else None
        handle = await self._resume_tokens.prepare(
            ResumeTokenRequest(
                workspace_id=self.workspace_id,
                run_id=self.run_id,
                workflow_id=(info.workflow_id or "") if info is not None else "",
                node_id=self.node_id,
                step_prefix=self._run.step_prefix,
                attempt=_attempt(),
                purpose="node_callback",
                expires_at=datetime.now(UTC) + timedelta(seconds=wait_s),
                connection_id=self._bound_credential_id(signing_connection),
            )
        )
        self.prepared_tokens.append(handle.token_id)
        return handle

    def _bound_credential_id(self, credential_type: str | None) -> str | None:
        """The credential this step binds for `credential_type`, when it is a
        stored one (a uuid). A secret reference resolves elsewhere and cannot
        vouch for a callback, so it is not recorded."""
        if credential_type is None:
            return None
        bound = self._node.credentials.get(credential_type)
        try:
            return str(uuid.UUID(bound)) if bound else None
        except ValueError:
            return None

    def suspend(self, how: CallbackWait | PollWait, *, state: dict[str, Any]) -> NoReturn:
        """§17.13: raise `StepSuspended`. The node-step activity turns it into
        a suspended `StepResult` (F2.2); until then it is a `BaseException` the
        boundary does not catch, which is what keeps a node's own
        `except Exception` from swallowing it."""
        raise_suspended(how, state)

    def state(self) -> dict[str, Any]:
        return dict(self._state)

    def dry_run(self) -> bool:
        """2.9.0: the side-effect guard asked this step to build its request
        and skip the call (Step Workbench D8)."""
        return self._dry_run

    def report_sent(self, record: dict[str, Any]) -> None:
        """2.9.0 (Step Workbench 1.4): buffer what this step sent. The last
        report wins; it is redacted once, on the way to the step row."""
        self._sent = dict(record)

    def sent_record(self) -> dict[str, Any] | None:
        """The reported Sent record, redacted, with `dry_run` stamped on so a
        reader never mistakes a request that was built for one that went out."""
        if self._sent is None:
            return None
        record = redact_sent(self._sent, self._secrets)
        if self._dry_run:
            record["dry_run"] = True
        return record

    def report_logs(self, lines: list[str]) -> None:
        """§17.3 (D16 F): buffer what this step's code printed. `_execute_step`
        writes it onto the `run_steps` row — like `report_usage`, deliberately
        not the event stream, which a deployment may have off and which the run
        view refetches the row on anyway.

        Uncapped here; `capped_logs` trims once, at the write. Capping per call
        would let a node that reports twice keep twice as much. Reporting an
        empty list is meaningful: it is a node saying its code ran and printed
        nothing."""
        self.logs = [*(self.logs or []), *lines]

    def report_findings(self, findings: list[dict[str, Any]]) -> None:
        """2.8.0 (B2): buffer what this step found about its input. Written
        onto the `run_steps` row with `logs`, capped once by `capped_findings`."""
        self.findings = [*(self.findings or []), *findings]

    def variables(self) -> dict[str, Any]:
        """§17.3: this run's workflow variables as of this step's dispatch.

        A copy, and a snapshot: writes made during this step are not in it.
        Reading your own write back would make a value depend on where in the
        node it was read, which is the confusion `$vars` exists to remove — a
        variable changes between steps, never inside one."""
        return dict(self._variables)

    def set_variable(self, name: str, value: Any) -> None:
        """§17.3: buffer a workflow-variable write for the rest of the run.

        Sync, like `report_usage`, and for the same reason: `_execute_step`
        collects the buffer and the workflow applies it only when the step
        succeeded, so a node that raises half way through never leaves the run
        holding a partial update (D-V4)."""
        self.variable_updates[name] = value

    async def model_profile(self, name: str | None = None) -> dict[str, Any]:
        if self._models is None:
            raise NotImplementedError("worker booted without a model resolver")
        profile = await self._models.resolve_profile(self.workspace_id, name)
        if profile is None:
            what = f"model profile {name!r}" if name else "a default model profile"
            raise KeyError(f"workspace has no {what}")
        return profile

    async def model_route(
        self, *, tier: str | None = None, name: str | None = None
    ) -> list[dict[str, Any]]:
        if self._models is None:
            raise NotImplementedError("worker booted without a model resolver")
        profiles = await self._models.resolve_route(self.workspace_id, tier=tier, profile_name=name)
        if not profiles:
            what = f"model profile {name!r}" if name else "a default model profile"
            raise KeyError(f"workspace has no {what}")
        return profiles

    async def resolve_agent(
        self, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None:
        """The Agent step's published-agent read. Bound to this run's
        workspace, so a node can never name another tenant's agent. Unavailable
        on workers booted without a DB handle (in-memory/dev) — fail loudly
        there, like `ctx.assets`, rather than pretend the agent is missing."""
        if self._agents is None:
            raise RuntimeError("agent source is not configured on this worker")
        return await self._agents.resolve_agent(self.workspace_id, agent_id, version_id=version_id)

    async def skill_versions(self, skill_version_ids: list[str]) -> list[dict[str, Any]]:
        """P4.8 slot ④: the pinned skill versions, workspace-bound like
        `resolve_agent`. Rows come back as stored — matching ids to rows,
        gating on `scan_status` and parsing the SKILL.md body are the caller's,
        because that format lives in the AI layer."""
        if not skill_version_ids:
            return []
        if self._skills is None:
            raise RuntimeError("skill source is not configured on this worker")
        return await self._skills.resolve_skills(self.workspace_id, list(skill_version_ids))

    async def knowledge_search(
        self,
        kb_id: str,
        query: str,
        *,
        k: int | None = None,
        mode: str | None = None,
        min_score: float | None = None,
        filters: dict[str, Any] | None = None,
        kb_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """P6.2 retrieval for a pipeline node, bound to this run's workspace so
        a node can never search another tenant's knowledge base. Same service,
        and so the same ranked chunks, the managed `knowledge.search` tool gives
        an agent and `ctx.knowledge()` gives the `knowledge_search` node.

        Two translations sit here rather than in the seam, because P2.1 (D-K10)
        left one `Retriever` and this is the older of its two callers:

        - `min_score` is this method's name for what the seam spells
          `threshold`. Both mean the KB's `retriever_min_score` overridden per
          call; the argument keeps its name because it is the published node
          contract (§17.3, contracts 1.15.0).
        - The seam returns a `RetrievalPayload` — chunks plus the config the
          search actually resolved to. This flattens it back to the plain dicts
          this method has always returned, dropping `used` and the neighbour
          chunks the payload may carry, which no caller here asks for. A node
          wanting either reaches `ctx.knowledge()` instead.
        """
        if self._retriever is None:
            raise RuntimeError(
                "this worker has no knowledge backend configured, so this step "
                "cannot search a knowledge base"
            )
        # D2: `kb_ids` only when there are several, so a one-base search is
        # the call it always was.
        federated = kb_ids is not None and len(kb_ids) > 1
        payload = await self._retriever.search(
            self.workspace_id,
            kb_ids[0] if federated and kb_ids else kb_id,
            query,
            k=k,
            mode=mode,
            threshold=min_score,
            filters=filters,
            kb_ids=kb_ids if federated else None,
        )
        return [
            {
                "id": chunk.id,
                "text": chunk.text,
                "score": chunk.score,
                "document_id": chunk.document_id,
                "ord": chunk.ord,
                "metadata": dict(chunk.metadata),
                **({"kb_id": chunk.kb_id} if federated else {}),
                # 5.7: what a model's answer cites — additive keys.
                "document_title": chunk.document_title,
                **({"citation": _citation_dict(chunk.citation)} if chunk.citation else {}),
            }
            for chunk in payload.chunks
            if not chunk.is_context
        ]

    async def check(
        self,
        detector: str,
        text: str,
        *,
        direction: Literal["in", "out"] = "out",
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """WS4 single-detector check for a pipeline node.

        Deliberately *not* a `GuardrailRunner` pass: the runner fans a text
        through every detector of a tier and folds workspace rules over the
        verdicts, which is right for the tiers that run without anyone asking.
        Here the node's own params are the policy — it named one detector — so
        the rule table would silently retarget a check the author wrote.

        Fail-open on a crash or a timeout (`detector_error: True`), under the
        same per-detector budget the inline tier applies: diverging would mean
        one detector failure blocks a pipeline but not a crew. An unregistered
        name raises instead, because that is an authoring mistake and a check
        that silently never runs is the worse failure."""
        registered = self._detectors or {}
        found = registered.get(detector)
        if found is None:
            raise NodeConfigurationError(
                f"unknown guardrail detector {detector!r}; this workspace has "
                f"{', '.join(sorted(registered)) or 'none'} installed"
            )
        guard_ctx = GuardrailContext(
            workspace_id=self.workspace_id,
            direction=direction,
            run_id=self.run_id,
            step_id=self.node_id,
            config=dict(config or {}),
            judge=await self._judge(),
        )
        try:
            async with asyncio.timeout(DEFAULT_DETECTOR_TIMEOUT_S):
                verdict = await found.check(text, guard_ctx)
        except Exception as error:
            result = {
                "action": "allow",
                "detail": f"detector error ({type(error).__name__}): {error}",
                "redacted_text": None,
                "confidence": 0.0,
                "detector_error": True,
            }
        else:
            result = {
                "action": verdict.action,
                "detail": verdict.detail,
                "redacted_text": verdict.redacted_text,
                "confidence": verdict.confidence,
                "detector_error": False,
            }
        await self._record_check(detector, direction, result)
        return result

    async def _judge(self) -> Any | None:
        """The workspace's judge callable, resolved once per step. Judge-tier
        detectors need it; a workspace with no `guardrail_model_profile` set
        yields None and those detectors fail open by their own contract."""
        if self._guardrails is None:
            return None
        if not self._judge_resolved:
            self._judge_fn = await self._guardrails.judge(
                self.workspace_id, run_id=self.run_id, step_id=self.node_id
            )
            self._judge_resolved = True
        return self._judge_fn

    async def _record_check(
        self, detector: str, direction: Literal["in", "out"], result: dict[str, Any]
    ) -> None:
        """A node's verdict is a workspace guardrail observation, so it lands in
        `guardrail_events` like any other — same writer, same record shape.

        Clean allows are skipped, exactly as `StepGuard` skips them: a Check
        node runs once per *item*, so recording every pass would write a row
        per item of every batch and bury the decisions someone needs to find.
        A detail-carrying allow (a low-confidence hit, a detector error) is not
        clean and is recorded."""
        if self._guardrails is None:
            return
        if result["action"] == "allow" and result["detail"] is None:
            return
        await self._guardrails.record_event(
            GuardrailEventRecord(
                workspace_id=self.workspace_id,
                run_id=self.run_id,
                step_id=self.node_id,
                # OB2-T7: a Check node runs inside the step, so the run's own
                # coordinates are the decision's attribution — as for StepGuard.
                flow_id=self._run.flow_id,
                flow_version=self._run.flow_version,
                detector=detector,
                direction=direction,
                tier="inline",
                action=result["action"],
                detail=result["detail"],
                confidence=result["confidence"],
                detector_error=result["detector_error"],
            )
        )

    async def run_tool(self, tool: ToolSpec, input: dict[str, Any]) -> ToolResult:
        """§17.6 tool execution for a node, through the same `ToolRuntime` the
        crew harness's shim runs on — so a tool behaves identically under a
        crew and under a pipeline Agent step.

        The engine keeps the choke point rather than handing the node the raw
        runtime: workspace scoping, this run's binary store (§6.2 — a read tool
        that returns bytes stores refs, never inline payloads) and the
        idempotency-key policy are decided once, here.

        D2: a side-effecting tool runs here only when its attachment carries
        `allow_autonomous` (SEC-F3/§6.8) — the explicit, audit-logged per-tool
        opt-out from the approval gate, the same flag the crew harness honors in
        `_approval_gate`. Without it the call would have to seek approval, and a
        pipeline step has no §6.8 seam to park on, so it is refused rather than
        run unapproved. The node partitions its agent's tools and refuses first;
        this is the second line of defence, and the one that holds if a node
        forgets."""
        if tool.side_effecting and not tool.allow_autonomous:
            raise ApplicationError(
                _autonomy_refusal([tool.id]),
                non_retryable=True,
            )
        if self._tool_runtime is None:
            raise RuntimeError("tool runtime is not configured on this worker")
        # P14 F2: `binary_store` is additive at load time but not at call time —
        # a third-party runtime still on the 1.0 signature would TypeError on it.
        extra = {"binary_store": self} if accepts_binary_store(type(self._tool_runtime)) else {}
        return await self._tool_runtime.execute(
            tool,
            input,
            workspace_id=self.workspace_id,
            # §17.6 requires a key for a side-effecting tool and forbids nothing
            # for a read-only one, where a key would only cost a store round-trip.
            idempotency_key=(
                self._tool_idempotency_key(tool, input) if tool.side_effecting else None
            ),
            limits=ToolLimits(),
            **extra,
        )

    def _tool_idempotency_key(self, tool: ToolSpec, input: dict[str, Any]) -> str:
        """The dedup key for one side-effecting call (§17.6, TD2/A2).

        The window this exists for: the tool executed, the checkpoint write
        failed, Temporal retries the activity, and the node re-runs its whole
        tool loop from the top. A retry must not send the email twice.

        Four parts, each earning its place. `run_id`/`node_id` scope the key to
        this step. The **ordinal** makes two calls the agent genuinely meant to
        repeat into two sends, matching the crew's `{run_id}:{turn}:{tool_call_id}`
        — a key of tool+input alone would silently collapse them into one and
        report `deduplicated`. The **input digest** covers the case the ordinal
        cannot: a retry re-runs the *model*, which is nondeterministic, so call
        #2 on the retry may be a different call than call #2 was. Without the
        digest that divergence would return the first attempt's result for a
        call that never ran — the agent told "emailed Bob" when it asked to
        email Carol. With it, a diverging call misses the cache and executes,
        while an identical replay hits it and dedups.

        `default=str` keeps the digest total over inputs holding dates or
        Decimals; `sort_keys` keeps it stable across dict ordering."""
        self._tool_calls += 1
        payload = json.dumps({"tool": tool.id, "input": input}, sort_keys=True, default=str)
        digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
        return f"{self.run_id}:{self.node_id}:{self._tool_calls}:{digest}"


def _citation_dict(citation: Any) -> dict[str, Any]:
    """5.7: a chunk's citation as plain JSON, empty fields left out."""
    data = dataclasses.asdict(citation)
    return {key: value for key, value in data.items() if value not in ("", None)}

"""Activity-side seams for refs-not-payloads (§6.2): the object store where
node outputs live, the flow source `load_execution_plan` reads, and the
`emit_output` destination. Constructed at worker boot and carried on
`RuntimeContext` (§6.5).

The in-memory store backs tests; the filesystem store backs single-node dev
(`TAMTREE_OBJECT_STORE=file://…`, §18.1 — restricted to single-node by A1);
an S3-compatible store lands with WS8.
"""

import contextlib
import hashlib
import json
import re
import secrets
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from tamtree_kernel import FlowDefinition
from tamtree_kernel.ids import uuid7

# P2.1 (D-K10) / P9.1 (D-K11): the knowledge seams — read through `Retriever`,
# write through `Indexer` — are declared in the SDK rather than here, because
# `ExecutionContext.knowledge()` / `.indexing()` have to name them and the SDK
# may not import any other Tamtree package (import-linter Rule 5) — the same
# reason `AssetStore` lives there. Re-exported so engine-side code reads as
# though they sat with the other seams, which is where a reader will look.
from tamtree_plugin_sdk.indexing import IndexedItem, Indexer, IndexItem, IndexResult
from tamtree_plugin_sdk.retrieval import RetrievalPayload, RetrievalUsed, RetrievedChunk, Retriever
from tamtree_plugin_sdk.suspension import ResumeHandle

from tamtree_engine.lifecycle import RunLifecycleStatus

if TYPE_CHECKING:
    from tamtree_kernel.events import RunEvent, TokenEvent
    from tamtree_kernel.guardrails import GuardrailEventRecord, GuardrailRule
    from tamtree_plugin_sdk.http_client import SafeHttpClient
    from temporalio.client import Client

    from tamtree_engine.digest import DigestRunSpec
    from tamtree_engine.models import (
        AppBuildResult,
        AppBuildTarget,
        AppDeploymentReconcileResult,
        CaseRunRefused,
        ClaimedReply,
        CodePackageResolveResult,
        DigestAdded,
        DigestEntry,
        DigestKey,
        DigestSettings,
        DigestStatus,
        EgressGatewayResult,
        ErrorReport,
        EvalCaseOutcome,
        EvalPlan,
        ExpiredMessage,
        GuardrailDriftTarget,
        HumanMessage,
        IngestPlan,
        IngestResult,
        KbSyncDueKb,
        OnlineEvalTarget,
        OnlineJudgeOutcome,
        OnlineRollupResult,
        OnlineSampleRun,
        PolledRunSpec,
        PolledTrigger,
        PromotionGateItem,
        PromotionOutcome,
        PublishedFlow,
        ResumeTokenRecord,
        ResumeTokenRequest,
        RunOrigin,
        RuntimeReconcileResult,
        SkillScanResult,
        StepRecord,
        StrandedConversation,
        StrandedRun,
        TriggeredRun,
        UsageTotals,
    )

__all__ = [
    "AgentSource",
    "CallbackDirectory",
    "CodePackageGateway",
    "ConversationQueueSweeper",
    "DigestStore",
    "ErrorReporter",
    "EvalGateway",
    "EventPublisher",
    "FileObjectStore",
    "FlowProvider",
    "GuardrailGateway",
    "InMemoryObjectStore",
    "IndexItem",
    "IndexResult",
    "IndexedItem",
    "Indexer",
    "Ingestor",
    "KbStore",
    "KbSyncScanner",
    "ModelResolver",
    "ObjectStore",
    "ObjectStoreTenantError",
    "OutputDeliverer",
    "PartitionMaintainer",
    "PluginGate",
    "RetrievalPayload",
    "RetrievalUsed",
    "RetrievedChunk",
    "Retriever",
    "RunStore",
    "SearchIndexMaintainer",
    "SegmentRunner",
    "SkillScanGateway",
    "SkillSource",
    "StrandedRunScanner",
    "TraceStore",
    "WorkspaceObjectStore",
    "WorkspaceRuntimeReconciler",
    "crew_fs_key",
    "crew_member_fs_key",
    "draft_definition_key",
    "member_reply_key",
    "nested_trigger_input_key",
    "run_options_key",
    "run_scratch_key",
    "step_output_key",
    "tool_calls_key",
    "tool_result_key",
    "trigger_input_key",
]


def crew_fs_key(workspace_id: str, run_id: str) -> str:
    """A crew run's scratch filesystem doc. The same key as
    `tamtree_ai.fsbackend.crew_fs_key`, restated because the engine does not
    import `tamtree_ai`; CE15's `code_run` activity reads and writes it while
    the segment that owns it is parked."""
    return f"ws/{workspace_id}/runs/{run_id}/crew-fs.json"


def crew_member_fs_key(workspace_id: str, run_id: str, lead_turn: int, call_id: str) -> str:
    """Crew economy B1: one delegation's own scratch filesystem doc. Members
    run at the same time, each writing its doc back whole, so they cannot share
    the lead's. Under the run, so deleting the run's prefix reaches it. The
    same key as `tamtree_ai.fsbackend.crew_member_fs_key`."""
    return f"ws/{workspace_id}/runs/{run_id}/crew-fs/{lead_turn}-{call_id}.json"


def step_output_key(workspace_id: str, run_id: str, node_id: str) -> str:
    """Deterministic per-(run, node) key: at-least-once activity retries
    overwrite the same doc (idempotent writes keyed by run/step, §6.5)."""
    return f"ws/{workspace_id}/runs/{run_id}/steps/{node_id}/output.json"


def run_scratch_key(workspace_id: str, run_id: str, binary_id: str) -> str:
    """AD2.1: where a run's `put_binary` scratch lives. Under the run's own
    folder, so the bytes last as long as the run needs them (a run parked past
    the scratch TTL keeps them) and go with it on privacy erase. The orphan
    sweep reclaims them once the run has finished (`gc_orphan_objects`).
    Writers with no run (the global `ws/{ws}/binary/{id}` layout) are read the
    same way: a `BinaryRef` carries its full `storage_key`."""
    return f"ws/{workspace_id}/runs/{run_id}/binary/{binary_id}"


def draft_definition_key(workspace_id: str, run_id: str) -> str:
    """Where an editor test-run's definition snapshot lives (§6.2: draft runs
    carry `flow_version = 0` and the definition rides `runs.input_ref` so the
    run stays replayable). Deterministic from the RunInput fields alone, so
    `load_execution_plan` needs no extra lookup to find it."""
    return f"ws/{workspace_id}/runs/{run_id}/definition.json"


def run_options_key(workspace_id: str, run_id: str) -> str:
    """Where a draft run's options doc lives (P3.4 partial execution): the
    studio API writes `{"start_node_id": …}` here when the editor asks to run
    from a specific node, and `load_execution_plan` narrows the plan to that
    node and its downstream. Deterministic from the RunInput fields alone."""
    return f"ws/{workspace_id}/runs/{run_id}/options.json"


def trigger_input_key(workspace_id: str, run_id: str) -> str:
    """Where a triggered run's inbound payload lives (P3.2): the ingress
    writes `{port: [items]}` here at run creation (recorded as the run's
    `input_ref`) and `run_node` injects it as the trigger node's inputs.
    Deterministic from the RunInput fields alone."""
    return f"ws/{workspace_id}/runs/{run_id}/trigger.json"


def tool_calls_key(workspace_id: str, run_id: str) -> str:
    """Where a simulate-mode run's recorded tool calls live (P7.4): the
    harness appends every `ToolRuntime` call it observed (`{"name", "args",
    "key"}`, deduped by the §17.6 idempotency key so activity retries never
    double-record), and the eval gateway reads them back for the
    `tool_called`/`tool_not_called` assertions."""
    return f"ws/{workspace_id}/runs/{run_id}/toolcalls.json"


def tool_result_key(workspace_id: str, run_id: str, idempotency_key: str, call_id: str) -> str:
    """Crew step mode S3: a `run_tool` result too big for workflow history.
    Keyed by the call's idempotency key, so a retried activity overwrites its
    own doc; the harness reads back the key it is handed.

    Crew economy A1: not by the bare call id. Some providers number ids per
    reply, so two members working at once can both hold `call_0`; the
    idempotency key carries the member's delegation and turn as well. It is
    hashed because it holds `:` and a provider-chosen id, neither of which
    belongs in an object path. With no idempotency key, the call id."""
    name = hashlib.sha256(idempotency_key.encode()).hexdigest()[:32] if idempotency_key else call_id
    return f"ws/{workspace_id}/runs/{run_id}/tool-results/{name}.json"


def member_reply_key(workspace_id: str, run_id: str, lead_turn: int, call_id: str) -> str:
    """Crew step mode S4b: a member's reply too big for workflow history.
    Keyed by its delegation, so a retried step overwrites its own doc; the
    lead's `task` reads it back when the delegation resumes."""
    return f"ws/{workspace_id}/runs/{run_id}/member-replies/{lead_turn}-{call_id}.json"


def nested_trigger_input_key(workspace_id: str, run_id: str, step_prefix: str) -> str:
    """P4.10 pipeline-as-tool: a nested pipeline shares the parent's run row,
    so its trigger payload cannot use the parent's `trigger.json`. The step
    prefix (dot-terminated, unique per call) namespaces it. Empty prefix →
    the plain top-level key, so top-level runs are unaffected."""
    if not step_prefix:
        return trigger_input_key(workspace_id, run_id)
    return f"ws/{workspace_id}/runs/{run_id}/nested/{step_prefix}trigger.json"


@runtime_checkable
class ObjectStore(Protocol):
    async def put_json(self, key: str, value: Any) -> None: ...

    async def get_json(self, key: str) -> Any | None: ...  # None when absent

    async def put_bytes(self, key: str, data: bytes) -> None: ...

    async def get_bytes(self, key: str) -> bytes | None: ...

    def stream_bytes(self, key: str) -> AsyncIterator[bytes]:
        """Yield the object's bytes in chunks, so a large download never buffers
        the whole object in RAM (R4). A missing object yields nothing (an empty
        stream), the streaming analogue of `get_bytes` returning None.

        Additive: the in-repo backends implement it directly, and
        `WorkspaceObjectStore` falls back to a single `get_bytes` chunk for any
        composed backend that predates this method — so third-party stores keep
        working without change."""
        ...

    async def delete_prefix(self, prefix: str) -> None:
        """Delete every object whose key starts with `prefix` (both the JSON
        and raw channels). Used by the GDPR erase sweep (P6.8) to drop all of a
        subject's run payloads under `ws/{ws}/runs/{run_id}/`. A prefix with no
        matches is a no-op."""
        ...

    def iter_keys(self, prefix: str) -> AsyncIterator[tuple[str, datetime]]:
        """Yield `(logical_key, last_modified_utc)` for every object under
        `prefix` (T9.2 GC). The key is the logical key (no channel suffix, no
        backend prefix) so callers work in the same key space as
        `get_bytes`/`delete`. Additive: `WorkspaceObjectStore` falls back to an
        empty iterator for any composed backend that predates this method, so
        third-party stores keep working (GC just finds nothing there)."""
        ...

    async def delete(self, key: str) -> None:
        """Delete a single object by logical key across both channels (T9.2 GC
        reclaims `ws/{ws}/binary/{id}` leaves, which `delete_prefix` cannot —
        its trailing-slash semantics only match child paths like an asset's
        `{id}/content`). A missing key is a no-op. Additive: composed backends
        without it are treated as no-op by `WorkspaceObjectStore`."""
        ...

    async def presign_get(self, key: str, *, expires_s: int, download_name: str) -> str | None:
        """T9.4: return a time-boxed URL that fetches the object's bytes
        directly from the backing store (offloading a large download from the
        API process), or **None** when the backend cannot presign. Only an
        S3-compatible store returns a URL; `file://`/in-memory return None and
        the caller keeps proxy-streaming. The URL carries an attachment
        `Content-Disposition` so SEC-E5 (never inline) survives the redirect.
        Additive: `WorkspaceObjectStore` returns None for any composed backend
        that predates this method."""
        ...


@runtime_checkable
class FlowProvider(Protocol):
    """Where `load_execution_plan` gets the flow snapshot (§6.5). Takes the
    workspace so DB-backed providers read under the RLS tenant context."""

    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition: ...

    async def resolve_published(self, workspace_id: str, flow_id: str) -> "PublishedFlow | None":
        """P4.10 nesting: pin a referenced flow to its currently published
        version and §6.11 queue — the crew-as-node child and the
        pipeline-as-tool call both compose by reference against the live
        publish. None when the flow has no published version (the caller
        fails the step loudly rather than running a stale draft)."""
        ...


@runtime_checkable
class OutputDeliverer(Protocol):
    """`emit_output` destination (§6.5); honors the idempotency key so
    at-least-once delivery attempts collapse to one send."""

    async def deliver(self, run_id: str, idempotency_key: str, payload: Any) -> None: ...


@runtime_checkable
class CallbackDirectory(Protocol):
    """Engine API E1: does this flow have somewhere to deliver to? Asked once
    per run, at plan load, so a run nobody listens to starts no delivery
    workflow. Server-side: `flow_callbacks`, read under RLS."""

    async def has_callback(self, workspace_id: str, flow_id: str) -> bool: ...


@runtime_checkable
class ResumeTokenStore(Protocol):
    """§17.13 step suspension (cloud-functions F2): the `resume_tokens` table,
    as the worker writes it. Server-side: `resume_tokens.DbResumeTokenStore`
    on the engine role, under RLS.

    The token is a bearer capability, so it leaves `prepare` once, inside the
    handle's URL, and is never read back: every later call names the row by
    `token_id`, and only the public resume route (which holds the token)
    finds a row by its hash."""

    async def prepare(self, request: "ResumeTokenRequest") -> ResumeHandle: ...

    async def prepare_wait(self, request: "ResumeTokenRequest") -> ResumeHandle:
        """A Wait node's token (`purpose="wait_webhook"`), minted at most once
        per `(run_id, step_prefix, node_id)`: the step evaluating
        `$execution.resume_url` and the Wait itself both call this, and the
        second finds the first's — including one already spent by an early
        callback. It is sealed, so the same URL can be shown again."""
        ...

    async def mark_suspended(
        self, workspace_id: str, token_id: str, state: dict[str, Any]
    ) -> "str | None":
        """Store the node's `state` and move `prepared` → `suspended`. A token
        the route already spent (the callback beat the activity's return) keeps
        `spent` and still gets its state. Returns the status afterwards, or
        None when the row is gone or no longer resumable (revoked, expired)."""
        ...

    async def revoke(self, workspace_id: str, token_id: str) -> None:
        """`prepared`/`suspended` → `revoked`; any other status is left alone.
        Idempotent: the failure path and a cancel may both call it."""
        ...

    async def load(self, workspace_id: str, token_id: str) -> "ResumeTokenRecord | None": ...

    async def sweep(
        self, *, prepared_before: datetime, expired_before: datetime, limit_per_workspace: int
    ) -> tuple[int, int, list[str]]:
        """The tamtree-system resume-token sweep, across every workspace:
        revoke `prepared` tokens created before `prepared_before`, and delete
        rows whose `expires_at` is before `expired_before`. Returns
        `(revoked, deleted, event_refs)`, the refs being the deleted rows'
        callback bodies, which the caller removes from the object store.

        A Wait node's `prepared` token is never revoked here: the step that
        evaluates `$execution.resume_url` mints it, and the Wait may be hours
        downstream of that step, so its age says nothing about whether anyone
        will wait on it. It lives until `expires_at`, and a callback to a run
        that has ended is refused by the route (410)."""
        ...


@runtime_checkable
class ErrorReporter(Protocol):
    """D-E7: where the boundary's full capture goes.

    One row per boundary capture, keyed by the `ERR-` ref the tenant sees.
    A protocol rather than a direct write so Sentry/OTel can be a second
    implementation later without touching the boundary — and so the engine
    keeps its no-DB-imports rule (§20.2). Implementations must be best-effort
    from the caller's point of view: raising here must never be what turns one
    failed run into two.
    """

    async def report(self, report: "ErrorReport") -> None: ...

    async def purge_expired(self, *, now: "datetime", retention_days: int) -> int:
        """§10.4: drop reports past the retention window, returning how many.

        These rows are debugging aids containing tenant data (the motivating
        incident's traceback carried the failing SQL's parameters), not an
        audit log — they expire."""
        ...


@runtime_checkable
class RunStore(Protocol):
    """§6.2 `runs`/`run_steps` lifecycle writes. The worker is the single
    status writer; implementations enforce `lifecycle.validate_transition`
    and keep step writes idempotent per (run_id, node_id)."""

    async def transition_run(
        self,
        workspace_id: str,
        run_id: str,
        status: RunLifecycleStatus,
        *,
        error: dict[str, str] | None = None,
        output_ref: str | None = None,
    ) -> str | None:
        """Returns the run-level `output_ref` assembled on a `succeeded`
        terminal transition (else `None`) — the caller's terminal event
        carries it straight through, no second read.

        `output_ref` names the run's output outright and wins over the one
        assembled from its steps: a crew turn's answer is no step's output
        (chat run grouping A7)."""
        ...

    async def record_step(self, record: "StepRecord") -> None: ...

    async def budget_exceeded(self, workspace_id: str) -> bool:
        """P4.9 kill-switch check, run at every step boundary: True when the
        workspace's month-to-date `usage_ledger` spend has reached an enabled
        budget's monthly limit. No budget row (or a disabled one) is False."""
        ...

    async def usage_totals(self, workspace_id: str, run_id: str) -> "UsageTotals":
        """P4.9 rollup read-back (§6.5 `record_usage`): the SUM over the
        run's `run_steps` usage columns, for the terminal event."""
        ...

    async def largest_output_tokens(
        self, workspace_id: str, run_id: str, *, member: str | None
    ) -> int:
        """Crew economy C1: the most output one step of this agent has
        recorded in the run — the lead's (`member=None`) or one member's,
        across its delegations — read from its `crew.usage` rows. 0 if none."""
        ...

    async def spent_usd(self, workspace_id: str, run_id: str, *, step_prefix: str = "") -> float:
        """CE13: what the steps under `step_prefix` of this run have cost so
        far. A crew's lead, members and pipeline-as-tool children all write
        their rows under the crew's prefix, so one sum covers them; `""` is the
        whole run."""
        ...

    async def reserve_cost(
        self,
        workspace_id: str,
        run_id: str,
        key: str,
        amount_usd: float,
        *,
        cap_usd: float,
        step_prefix: str = "",
    ) -> bool:
        """Crew step mode S4d: reserve `amount_usd` of the run's cost cap for
        one model call, keyed so a retried step replaces its own reservation.
        The key starts with `step_prefix`, which scopes the reservations
        counted as well as the spend.
        True when the spend under `step_prefix`, every other live reservation
        and this one fit under `cap_usd`, atomically for the run; False, and
        nothing reserved, when they do not."""
        ...

    async def release_cost(self, workspace_id: str, run_id: str, key: str | None = None) -> None:
        """S4d: drop a settled reservation (its usage rows are recorded), or
        every one the run holds when `key` is None (the run has ended)."""
        ...

    async def agents_may_run_code(self, workspace_id: str) -> bool:
        """CE15: the workspace admin's "Agents may run code" switch, read
        before every `code_run` call so turning it off takes effect at once."""
        ...

    async def run_origin(self, workspace_id: str, run_id: str) -> "RunOrigin | None":
        """SEC5: the run row's `trigger_type` and `end_user_id`, so a crew step
        can tell whether its input came in on an external channel. None when
        the row is gone (the caller treats that as untrusted)."""
        ...

    async def clear_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str
    ) -> None:
        """§6.9 `finalize_conversation`: NULL `current_workflow_id` iff it
        still equals `workflow_id` — compare-and-swap so a finishing workflow
        never clobbers the pointer a racing message just re-wrote."""
        ...

    async def advance_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str, temporal: "Client"
    ) -> str | None:
        """Chat midturn message B3, at every ending of a chat turn: start the
        conversation's oldest queued turn on `temporal`, or clear the pointer
        when nothing waits. A compare-and-swap on `workflow_id` like
        `clear_conversation`, which it replaces. Returns the run started."""
        ...

    async def claim_queued_reply(
        self, workspace_id: str, conversation_id: str, *, run_id: str
    ) -> "ClaimedReply | None":
        """Chat midturn message B3: when a chat crew parks on a question,
        take the conversation's oldest waiting message as the reply —
        delivered to `run_id`, its own queued run cancelled. None when
        nothing waits."""
        ...

    async def take_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> "HumanMessage | None":
        """O9 (design §4.1): a turn's first message, read from
        `conversation_messages` when the Update that should have carried it
        never landed — and marked delivered to `run_id`, as `deliver_message`
        does. None when it is no longer this turn's to answer."""
        ...

    async def deliver_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> bool:
        """Chat midturn message B3: mark a `conversation_messages` row
        delivered to `run_id`, from `pending`. True when this run has it (now,
        or on a retry); False when it was cancelled, expired or delivered to
        another run, and the turn has nothing to answer.

        Serialized on the conversation's row lock, which routing holds while it
        offers the message: the crew can accept it before routing commits, and
        the row only becomes visible then."""
        ...

    async def create_triggered_run(
        self,
        workspace_id: str,
        flow_id: str,
        trigger_type: str,
        *,
        idempotency_key: str,
        trigger_id: str | None = None,
    ) -> "TriggeredRun | None":
        """§6.2 "created by the schedule": insert a queued run pinned to the
        flow's *published* version, or return None when the flow is inactive
        or unpublished (a Schedule may fire during deactivation). Idempotent
        per `idempotency_key` (at-least-once activity retries must not start
        two runs for one fire).

        `trigger_id` (P12.2 TR10e) records the fire — including a skip — on the
        trigger's health row; None records nothing."""
        ...

    async def create_error_run(
        self, workspace_id: str, flow_id: str, *, failed_run_id: str, idempotency_key: str
    ) -> "TriggeredRun | None":
        """P9.2 error workflows: insert a queued `trigger_type='error'` run
        of the handler flow, pinned to its published version. None (skip,
        never fail) when the handler is unpublished or not a pipeline, when
        the budget kill-switch is on, or when the failed run was itself an
        error run — error runs never cascade. Published is enough: unlike
        triggered runs, the handler needs no active trigger registration.
        Idempotent per `idempotency_key` (one handler run per failed run)."""
        ...

    async def create_polled_run(
        self,
        workspace_id: str,
        flow_id: str,
        trigger_id: str,
        *,
        specs: "list[PolledRunSpec]",
        cursor: dict[str, Any],
        seen_keys: list[str],
        sample: dict[str, Any] | None,
        error: str | None = None,
        filtered_delta: int = 0,
    ) -> "list[TriggeredRun] | None":
        """P12.1 TR1: insert the fire's `trigger_type='polling'` run(s) — one in
        `batch` mode, up to N in `per_item` — and advance `trigger_state`
        (cursor, seen_keys, health) **in the same transaction**, so a crash
        leaves either "not fired" or "fired and advanced", never a lost or
        duplicated batch. None (skip) when the flow is inactive/unpublished, the
        budget kill-switch is on, or the P9.7 quota is reached; the trigger
        items were already persisted at each spec's `input_ref`. Idempotent per
        spec `idempotency_key`.

        `error`/`filtered_delta` (P12.2 TR10b) carry the fire's filter outcome
        when it *also* created runs — a broken filter fails open, so the fire
        that let everything through is exactly the one whose `last_error` must
        say the filter is broken, and a partially-filtered batch still counts
        its dropped items."""
        ...

    async def load_poll_trigger(self, workspace_id: str, trigger_id: str) -> "PolledTrigger | None":
        """P12.1 TR1: the trigger's config + durable dedupe state for one fire,
        under workspace context (I1). None when the trigger is gone (a fire may
        race deactivation — the poll then completes quietly)."""
        ...

    async def poll_fire_runs(
        self, workspace_id: str, *, idempotency_prefix: str
    ) -> "list[TriggeredRun]":
        """P12.1 recovery: the runs already committed for one fire (their
        idempotency keys share `poll:{workflow_id}:`). Non-empty means a prior
        activity attempt committed the fire but crashed before returning — hand
        these back rather than re-fetching against the now-advanced cursor."""
        ...

    async def record_trigger_state(
        self,
        workspace_id: str,
        trigger_id: str,
        *,
        status: str,
        cursor: dict[str, Any] | None = None,
        seen_keys: list[str] | None = None,
        sample: dict[str, Any] | None = None,
        error: str | None = None,
        filtered_delta: int = 0,
    ) -> None:
        """P12.1 TR1 health/dedupe write for a fire that created no run — a
        baseline, an unchanged feed (`ok`), a gated skip (`skipped`), or a
        failed poll (`error`, sanitized message). Own best-effort transaction:
        observability never blocks execution (I8/P7.6)."""
        ...


class DigestStore(Protocol):
    """Digest (D2/D3): the `digest_items` rows and the runs a release starts.

    Rows are keyed `(workspace, digest name, key hash)`; the digest name finds
    its settings on the *active* Digest Trigger of that name. Every method is
    workspace-scoped (RLS, I1) except the two sweep reads, which walk the
    workspaces one transaction at a time like `ResumeTokenStore.sweep`."""

    async def add(
        self,
        workspace_id: str,
        digest_name: str,
        *,
        key: str,
        key_hash: str,
        payload: Any,
        source_ref: str | None = None,
    ) -> "DigestAdded | None":
        """Insert one waiting item. None when no active Digest Trigger has this
        name (nothing is written). `source_ref` makes a retried step converge:
        a second add with the same ref writes nothing and reports the first."""
        ...

    async def status(self, key: "DigestKey") -> "DigestStatus":
        """The key's waiting count and first/last times, with the active
        trigger's settings (None when the digest is not active)."""
        ...

    async def pending(self, key: "DigestKey", *, limit: int) -> "list[DigestEntry]":
        """Up to `limit` waiting rows, oldest first."""
        ...

    async def create_release_runs(
        self, key: "DigestKey", settings: "DigestSettings", *, specs: "list[DigestRunSpec]"
    ) -> "list[TriggeredRun] | None":
        """The release's exactly-once core: insert the `trigger_type='digest'`
        run row(s) and mark each spec's rows released to its run, in **one**
        transaction. None (nothing claimed) when admission refuses — inactive
        flow, budget, the P9.7 quota. Raises if a row was already claimed, so
        the transaction rolls back rather than releasing an item twice."""
        ...

    async def release_runs(
        self, workspace_id: str, *, idempotency_prefix: str
    ) -> "list[TriggeredRun]":
        """Recovery: the runs a release already committed (their idempotency
        keys share the prefix), for an activity that crashed after commit."""
        ...

    async def stranded(self, *, grace_s: int, limit_per_workspace: int) -> "list[DigestKey]":
        """D6: keys of active digests whose oldest waiting item is older than
        `max_wait + grace_s` — their signal was lost."""
        ...

    async def prune_released(self, *, before: datetime, limit_per_workspace: int) -> int:
        """Delete released rows older than `before`; returns how many."""
        ...


@runtime_checkable
class DeclarativeNodeGate(Protocol):
    """§17.8/H6 the workspace's declarative nodes, as the engine sees them.

    A declarative node is a row of tenant data, not an installed implementation,
    so `registry.nodes()` cannot answer for it — and the generic §17.3 runtime
    that executes one lives in `packages/nodes`, which the engine may not import
    (§20.2 rule 4). This seam is how both facts are honoured at once: the engine
    plans and dispatches the step, and the *implementation* of "run this spec"
    stays on the other side of the boundary, exactly as `Ingestor` does for the
    declarative knowledge source.

    A worker booted without this gate (the CLI local runner, the kernel smoke
    test, any registry-only boot) simply has no declarative nodes — the palette
    and the dispatch degrade to the registry, which is the pre-H6 behaviour.
    """

    async def node_manifests(self, workspace_id: str) -> dict[str, dict[str, Any]]:
        """`{type: NodeManifest-as-JSON}` for this workspace's declarative nodes.

        Plain dicts rather than models so the seam carries data, not a shared
        class; the engine validates them into `NodeManifest` on arrival. A row
        whose spec no longer parses is omitted rather than raising — one bad row
        must not stop every other step in the flow from planning."""
        ...

    async def run_node_operation(
        self,
        workspace_id: str,
        node_type: str,
        *,
        params: dict[str, Any],
        credential: dict[str, str] | None,
        items: list[dict[str, Any]],
        http: "SafeHttpClient",
    ) -> list[dict[str, Any]]:
        """Execute one declarative node's operation and return its output records.

        Already shaped by the node's `output` spec — objects, one per output
        item — so the engine wraps each in an `Item` and nothing else. Shaping
        belongs beside the spec that declares it, not in two places.
        """
        ...

    async def run_trigger_poll(
        self,
        workspace_id: str,
        node_type: str,
        *,
        params: dict[str, Any],
        credential: dict[str, str] | None,
        watermark: str | None,
        http: "SafeHttpClient",
    ) -> tuple[list[Any], str | None]:
        """Run one declarative trigger's poll (H8): records, and the watermark.

        Raw records rather than shaped items, because everything the poll path
        does next — the dedupe diff, the ingress filter, the fire-mode fan-out —
        is the polling trigger's existing machinery working on what the feed
        returned. The watermark is *returned* rather than written so it advances
        only inside the caller's state transaction: a raised poll advances
        nothing, which is the whole failure contract.

        `http` is **the step's own client** (`ctx.http()`), not one the gate
        builds: BC-F says a declarative node introduces no new trust surface, and
        the cheapest way to mean it is to give it the same egress-policed client
        the code-tier node in the next step is using. A second client here would
        be a second place for the policy to drift."""
        ...


@runtime_checkable
class PluginGate(Protocol):
    """§17.8 per-workspace plugin enablement, read at step execution. A
    community/plugin node may be disabled for a workspace after a run has
    already started; the worker checks this at the step boundary so an
    in-flight run stops using a node whose plugin was turned off. Returns the
    set of plugin manifest names explicitly disabled for the workspace (core
    plugins are never listed)."""

    async def disabled_plugins(self, workspace_id: str) -> frozenset[str]: ...


@runtime_checkable
class ModelResolver(Protocol):
    """Where AI nodes get their `model_profiles` row (P4.2, §5). Returns the
    profile as a plain dict (id/name/provider/model/params/api_key/
    is_default) with the credential already decrypted — the engine never
    sees the AI layer's types (§20.2 rule 4). `name=None` means the
    workspace default; None result means no such profile."""

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None: ...

    async def resolve_route(
        self,
        workspace_id: str,
        *,
        tier: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """P6.6: the ordered model-profile candidates for one model call
        (cascade). An explicit `profile_name` pins one profile; `tier` — a
        **model-collection slug**, historically one of `fast|balanced|deep` —
        resolves that collection's members in order; neither ⇒ the workspace
        default. A non-chat collection yields its head only (embeddings cannot
        fail over). Empty only when an explicit pin does not resolve."""
        ...

    async def resolve_builtin(self, workspace_id: str, builtin: str) -> dict[str, Any] | None:
        """The head of a predefined model collection (`composer` | `embedding`),
        falling back to the workspace default; None when neither exists.

        This is how a caller asks for a model *for a kind of work* rather than
        by name. The workspace default carries no modality of its own, so every
        non-chat caller that fell back to it could be handed a chat profile —
        an embedding request answered by a model that cannot embed."""
        ...

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        """P4.9: the `model_pricing` price-book row for a provider/model as
        `{"input_per_1k": Decimal, "output_per_1k": Decimal}` — None when the
        model is unpriced (the step's usage still ledgers with cost 0)."""
        ...

    async def test_connection(self, workspace_id: str, profile_id: str) -> dict[str, Any]:
        """CHG-B3 (§7): resolve + decrypt the profile **inside the worker** and
        probe the provider with one minimal completion. Returns
        `{"ok": bool, "message": str, "latency_ms": int}`. This is the seam that
        keeps provider-credential decryption out of the `api` process — `api`
        holds no provider credentials at all (architecture §7)."""
        ...


# `Retriever` was declared here through P6.2. It moved to `tamtree_kernel.retrieval`
# in P2.1 (imported and re-exported at the top of this module) and is not
# redeclared: `ExecutionContext.knowledge()` has to name it, the SDK may not
# import the engine, and two protocols over one knowledge base is exactly the
# divergence D-K10 exists to prevent. The SDK's is a superset — `threshold`
# spells what this one called `min_score`, and `alpha` / `neighbor_radius` /
# `rerank` / `explain` are new — and it returns a `RetrievalPayload` rather than
# bare dicts. `ctx.knowledge_search` still hands nodes plain dicts, by flattening
# that payload in `activities/pipeline.py`.


@runtime_checkable
class SegmentRunner(Protocol):
    """Where `run_crew_segment` runs the deepagents harness (§6.4/§5.1).
    The implementation lives in `packages/ai` (§20.2 rule 3 keeps
    deepagents/langchain out of the engine), so the seam speaks plain
    dicts — a `CrewSegmentInput` dump in, a `SegmentResult`-shaped dict
    (plus an optional `"steps"` list of `StepRecord`-shaped dicts for the
    delegation trace) out. `heartbeat` is called once per superstep and from
    a background ticker so the activity's 90 s heartbeat window (§6.5) stays
    fed; each call may pass one details dict, `{"usage_steps": [...]}` — the
    segment's usage rows so far, kept by Temporal across attempts so a dead
    attempt's spend is still ledgered (crew segment resilience A3)."""

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        # Crew step mode S4d: hold the run's cap for each model call's
        # estimate. Passed only when the run has a cap.
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]: ...

    async def extract_memory(self, payload: dict[str, Any]) -> None:
        """P6.4 post-conversation per-end-user memory extraction: read the
        conversation transcript from the thread store, summarize durable facts
        with the workspace's model, embed them, and write scope=user memories
        through the registry's `MemoryStore`. `payload` is an
        `ExtractUserMemoryInput` dump. Best-effort — never raises."""
        ...

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        """P6.8 GDPR erase: delete the LangGraph checkpoint rows for each of the
        subject's conversations. The `threads` schema is reachable only from the
        ai-worker (§10.3), so the privacy sweep dispatches this through the
        `PrivacyEraseWorkflow` rather than touching the checkpointer from the
        API. Idempotent — erasing an already-empty thread is a no-op."""
        ...


@runtime_checkable
class AgentSource(Protocol):
    """Where an `ai_root` node gets a reusable agent's published config
    (P-AGENTS). Structurally the same seam `packages/ai` already declares for
    the crew harness — restated here so the engine can hold it without
    importing the AI layer (§20.2 rule 4), and so it speaks plain dicts:
    `instructions`, `model_profile`, `model_tier`, `persona`, `policies`,
    `skills` (skill_version_ids), `tools` (ToolSpec dicts), plus the crew-only
    `allow_general_subagents`/`memory_mode`. None ⇒ the agent is gone or has no
    published version."""

    async def resolve_agent(
        self, workspace_id: str, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None: ...


@runtime_checkable
class SkillSource(Protocol):
    """Resolves pinned `skill_version_id`s to their stored versions (P4.8) —
    each `{"id", "name", "content_md", "scan_status"}`. The engine passes the
    rows straight through to the node: SKILL.md is the AI layer's format, and
    `scan_status` is the AI layer's gate."""

    async def resolve_skills(
        self, workspace_id: str, skill_version_ids: list[str]
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class ComposerRunner(Protocol):
    """Where `run_composer_turn` runs the workflow-composer agent (§20.3).

    Same shape and the same reason as `SegmentRunner` above: the agent stack
    lives in `packages/ai`, so the seam speaks plain dicts. The turn's input is
    an object-store key rather than a payload — the definition and transcript
    are far too large for Temporal history — and what comes back is counters
    only (`status`, `revision`, `open_items`, tokens, cost). The composed
    definition reaches the client on the `composer_done` event, never through
    this return value.
    """

    async def run_turn(
        self, turn: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]: ...


@runtime_checkable
class KbStore(Protocol):
    """P6.1 knowledge-base lifecycle writer for `KbIngestWorkflow`. Owns the
    document status machine (pending → ingesting → ready/error) and reads the
    KB + document config the ingest needs; the heavy pipeline lives behind the
    `Ingestor` seam so this stays a thin DB seam (implemented in the server)."""

    async def prepare_ingest(self, workspace_id: str, document_id: str) -> "IngestPlan": ...

    async def complete_ingest(
        self, workspace_id: str, document_id: str, *, chunk_count: int
    ) -> None: ...

    async def fail_ingest(self, workspace_id: str, document_id: str, *, error: str) -> None: ...

    async def pending_children(self, workspace_id: str, document_id: str) -> list[str]:
        """The `pending` documents this one discovered — a crawl's pages, a
        folder's files — oldest first. Knowledge indexing 1.3: the parent's
        `KbIngestWorkflow` starts one ingest each once the parent is recorded."""
        ...


@runtime_checkable
class Ingestor(Protocol):
    """P6.1 the heavy ingest pipeline for one document: fetch (via the
    registry's `KnowledgeSource`) → parse → chunk → embed → `ensure_collection`
    + `upsert` through the workspace's `VectorStoreAdapter`. Implemented in the
    server (it composes nodes' parse/chunk, the AI embedder, and registry
    lookups), so the engine never imports the AI/nodes stacks (§20.2).

    `heartbeat` is the same seam `SegmentRunner` and `ComposerRunner` use, for
    the same reason: the implementation lives outside the engine, so it cannot
    import `temporalio` (Rule 4) and the activity hands it the call instead.
    The ingestor beats at every stage boundary and inside the embed and upsert
    loops — that is what keeps the activity's 90 s heartbeat window (§6.5) fed
    on a document large enough to need the full 30-minute budget.

    Optional, unlike the other two: `ServerIngestor` is also driven outside
    Temporal — the CLI local runner, the tests — where there is nothing to beat
    to, and a required argument would make each of those invent a no-op."""

    async def ingest(
        self, plan: "IngestPlan", *, heartbeat: Callable[[], None] | None = None
    ) -> "IngestResult": ...


@runtime_checkable
class GuardrailGateway(Protocol):
    """P7.1 WS4 seams for both guardrail tiers: the workspace's rule
    overrides, the judge callable for LLM detectors (built from
    `guardrail_model_profile`; None when unset), the append-only
    `guardrail_events` writer, and the two async-tier context loaders
    (chunk texts for groundedness, policy docs for policy_compliance).
    Implemented in the server; detectors themselves come from the plugin
    registry — this seam is config + persistence only."""

    async def rules(
        self, workspace_id: str, *, agent_version_id: str | None = None
    ) -> list["GuardrailRule"]: ...

    async def judge(
        self, workspace_id: str, *, run_id: str | None = None, step_id: str | None = None
    ) -> Callable[[str, str], Awaitable[str]] | None:
        """An async `(system_prompt, user_prompt) -> completion_text` bound
        to the workspace's guardrail model profile, or None when unset.

        `run_id`/`step_id` attribute the judge's own spend to the step that
        provoked it. Optional: the API preview endpoints call a judge with no
        run behind them, and their spend ledgers unattributed rather than not
        at all."""
        ...

    async def record_event(self, record: "GuardrailEventRecord") -> None: ...

    async def drift_targets(self) -> list["GuardrailDriftTarget"]:
        """OB2-T9: the workspaces this drift tick should visit, with their
        thresholds. The one cross-tenant read in the guardrail path — it asks
        *which* tenants to visit and reads nothing about a decision."""
        ...

    async def detect_drift(self, target: "GuardrailDriftTarget") -> list[str]:
        """One workspace's drift pass; returns the alerts that rose."""
        ...

    async def policy_docs(self, workspace_id: str) -> list[dict[str, Any]]:
        """Workspace policy documents as {"name", "content", "enforcement"}
        dicts (empty when the workspace has none — policy_compliance skips)."""
        ...


@runtime_checkable
class EvalGateway(Protocol):
    """P7.4 WS4 seams for `EvalRunWorkflow`. Implemented in the server —
    §20.2 rule 4 forbids the engine importing `tamtree_evals`, so everything
    catalog-shaped (assertion parsing, `evaluate_case`, `suite_score`, the
    judge chat callable) lives behind this seam, exactly like `Ingestor`
    keeps the AI stack out of the KB ingest activities."""

    async def load_plan(self, workspace_id: str, eval_run_id: str) -> "EvalPlan":
        """Read the `eval_runs` row plus its suite's case ids and the target
        flow's coordinates, and flip the row to `running`. Raises when the
        eval run, suite, or flow no longer resolves (the workflow then
        records the failure via `record_results`)."""
        ...

    async def create_case_run(
        self, workspace_id: str, *, eval_run_id: str, case_id: str, flow_id: str, flow_version: int
    ) -> "str | CaseRunRefused | None":
        """Create one queued child run (trigger_type `eval`) with the case's
        input staged as its trigger doc, and return its run id. Idempotent
        per (eval_run_id, case_id) — an activity retry returns the original
        run instead of starting a second one. None when the workspace's
        concurrent-run quota refuses the admit (P9.7) — the case then fails
        closed, like any other child-run failure. `CaseRunRefused` when the
        case no longer fits the flow (test-case-configuration K4): it fails
        closed with that detail, and no run is created."""
        ...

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
    ) -> "EvalCaseOutcome":
        """Assemble the finished child run as a `RunResult` (output doc /
        answer, recorded tool calls, cost/latency/tokens) and evaluate the
        case's assertions against it. Fail-closed: a failed/cancelled child
        run, or anything uncheckable, produces a failed outcome with detail —
        never a pass and never a raise."""
        ...

    async def record_results(
        self,
        workspace_id: str,
        eval_run_id: str,
        *,
        outcomes: "list[EvalCaseOutcome]",
        error: str | None = None,
    ) -> float:
        """Record the terminal eval run: weighted suite score + per-case
        results onto the `eval_runs` row (`failed` when `error` is set, else
        `succeeded`). Returns the recorded score. Idempotent."""
        ...

    # -- P7.6 online quality (same WS4 seam: judge + catalog stay server-side)

    async def list_online_targets(self) -> "list[OnlineEvalTarget]":
        """Workspaces with online sampling enabled (`online_eval_sample_pct`
        setting > 0), each with its sampling rate and drift delta."""
        ...

    async def sample_online_runs(
        self, workspace_id: str, *, sample_pct: float, lookback_hours: float
    ) -> "list[OnlineSampleRun]":
        """Sample completed prod runs (succeeded, non-eval trigger, a real
        published version) from the lookback window that have no
        `online_eval_samples` row yet — the anti-join is what makes a
        re-sampled window idempotent."""
        ...

    async def judge_online_sample(
        self, workspace_id: str, *, run_id: str, flow_id: str, flow_version: int
    ) -> "OnlineJudgeOutcome":
        """Judge one sampled run's output against the generic quality rubric
        (workspace `eval_judge_model_profile`), normalize the 1-5 verdict to
        0..1, and record the `online_eval_samples` row. Fail-soft: a judge
        failure records an error row (never raises, never blocks anything)."""
        ...

    async def rollup_quality(
        self, workspace_id: str, *, drift_delta: float
    ) -> "OnlineRollupResult":
        """Recompute `quality_rollups` per (flow, version, day) from the
        recent samples, then flag drift: a version whose 7-day sample-weighted
        rolling score sits more than `drift_delta` below its promotion-gate
        baseline (`flow_versions.eval_score`) gets `drift_alert` set and — on
        the false→true transition only — an `audit_log` row."""
        ...


@runtime_checkable
class PromotionGateway(Protocol):
    """P7.5 WS4 seam for `PromotionWorkflow`. Implemented in the server: after
    each gate's `EvalRunWorkflow` has run, read every gate's `eval_runs` score
    and, when all pass their thresholds, **activate** the candidate flow
    version (move `active_version_id`, stamp `flow_versions.eval_score`,
    re-register triggers for an active flow) — else flip the version to
    `blocked`. Fail-closed: a missing/failed/incomplete eval run never passes
    its gate. Idempotent (safe to replay on activity retry)."""

    async def finalize_promotion(
        self,
        workspace_id: str,
        *,
        flow_id: str,
        version_id: str,
        candidate_version: int,
        gates: "list[PromotionGateItem]",
    ) -> "PromotionOutcome": ...


@runtime_checkable
class SkillScanGateway(Protocol):
    """P7.8 WS3/D6 seam for `SkillScanWorkflow`. Implemented in the server: load
    the SKILL.md version, run the secret/entropy + size scan (reusing the P4.8
    interim scan) plus the P7.1 `injection` guardrail heuristic over the body,
    persist the verdict, and — on a clean/pending → quarantined flip — detach the
    version from every agent (`agent_skills`) and write one `audit_log` row, all
    in one RLS transaction. §20.2 rule 4 keeps the scan code and the guardrail
    detectors out of the engine, exactly like `EvalGateway`/`Ingestor`.

    Fail-closed: `mark_failed` (the workflow's error path) leaves the version
    `pending`, never `clean` — an unscannable version must never be attachable."""

    async def scan(self, workspace_id: str, skill_version_id: str) -> "SkillScanResult":
        """Scan the version, persist the verdict, and detach + audit on a flip
        into quarantine. Returns the recorded outcome (a no-op `skipped` result
        when the version was deleted before the scan ran)."""
        ...

    async def mark_failed(self, workspace_id: str, skill_version_id: str, *, error: str) -> None:
        """Fail-closed write: set the version `pending` (still non-attachable)
        so a scan that could not complete never leaves it `clean`."""
        ...


class CodePackageGateway(Protocol):
    """CN6/T3.2 seam for `CodePackageResolveWorkflow`. Implemented in the server:
    query the public registry for each declared package, fill in a blank version
    with the newest available *once*, record the exact version and the registry
    hash, and write the lockfile back to `code_package_sets`. §20.2 rule 4 keeps
    the registry client and the pip/npm rules out of the engine, exactly like
    `SkillScanGateway`.

    Fail-closed: `mark_failed` marks the set `failed`, never `ready`. Execution
    against a set that is not `ready` is a plain node error, so a set that could
    not be resolved can never turn into a registry fetch at run time."""

    async def resolve(self, workspace_id: str, package_set_id: str) -> "CodePackageResolveResult":
        """Resolve and lock the set. Returns a `skipped` result when the set was
        deleted before the job ran."""
        ...

    async def mark_failed(self, workspace_id: str, package_set_id: str, *, error: str) -> None:
        """Fail-closed write: mark the set `failed` with a sanitized reason."""
        ...


@runtime_checkable
class EventPublisher(Protocol):
    """§6.10 event fan-out. Lifecycle events ride the replayable Redis
    Stream (`run:{id}:events`); implementations assign the per-run monotonic
    `seq` and return the stream position (the SSE `id:`). Token deltas ride
    best-effort pub/sub, excluded from replay.

    `workspace_id` is required on `publish` (OB-T1): a `RunEvent` carries only
    its `run_id`, but the implementation that also *persists* the event writes
    an RLS-scoped row, and no non-owner role can look the workspace up from
    the run without already knowing it. Every publish site is inside an
    activity or HTTP handler that has the run in scope, so the caller passes
    what it already holds rather than the sink re-deriving it."""

    async def publish(self, event: "RunEvent", *, workspace_id: str) -> str: ...

    async def publish_token(self, event: "TokenEvent") -> None: ...

    async def close_run(self, run_id: str) -> None: ...  # start the 24 h post-terminal TTL


@runtime_checkable
class TraceStore(Protocol):
    """OB-T1 (WS7) trace lifecycle seam: the persisted `run_events` trace has a
    per-workspace retention window, swept by the daily `TraceRetentionWorkflow`
    tick. Row-level deletes, not partition drops — the worker's login is
    deliberately a non-owner (§10.1) and only the owner may drop a partition."""

    async def purge_expired_events(
        self, *, now: "datetime", max_deletes_per_workspace: int
    ) -> int: ...

    async def capture_prompts_enabled(self, workspace_id: str) -> bool:
        """OB-T2: whether this workspace stores each model call's prompt and
        response. Read per segment, not at boot, so a toggle takes effect on
        the next run without restarting a worker."""
        ...


@runtime_checkable
class PartitionMaintainer(Protocol):
    """OB2-T6 (§10.4) partition maintenance seam: keep the monthly partitions
    of the append-heavy tables ahead of the clock, swept by the daily
    `PartitionMaintenanceWorkflow` tick.

    The mirror image of `TraceStore`'s constraint — the worker may not own the
    DDL either way, so the implementation borrows the privilege from the table
    owner rather than holding it. Returns the number of partitions this call
    created, so a steady-state tick reports 0."""

    async def ensure_partitions(self, *, now: "datetime", months_ahead: int) -> int: ...

    async def reconcile_usage_month_totals(self) -> int:
        """R5: re-sum the month-to-date spend totals from the ledger, correct
        any that differ, and return how many were corrected (0 normally)."""
        ...

    async def reconcile_flow_run_days(self, *, days: int) -> int:
        """R13: recompute the last `days` UTC days of the per-flow run
        rollup from `runs` and the ledger, correct any rows that differ, and
        return how many were corrected (0 normally)."""
        ...

    async def sweep_idempotency_keys(self, *, max_rows: int) -> int:
        """Delete up to `max_rows` expired idempotency keys (stored tool
        results past their `expires_at`), returning how many were deleted."""
        ...


@runtime_checkable
class SearchIndexMaintainer(Protocol):
    """search-box S1: the nightly repair of the `search_documents` index.

    Postgres triggers keep the index current in each write's own transaction;
    this is the safety net for a write path that slipped past them. Returns
    `(workspaces, inserted, deleted)` summed over every workspace, so a
    healthy box reports `(n, 0, 0)`."""

    async def reconcile_all(self) -> tuple[int, int, int]: ...


@runtime_checkable
class WorkspaceRuntimeReconciler(Protocol):
    """D16 batch 3: the App Runtime's actuator seam — the thing that makes
    `workspace_runtimes` describe a cluster rather than an intention.

    Swept by `WorkspaceRuntimeSweepWorkflow` in `tamtree-system`, so like
    `KbSyncScanner` it reads across workspaces and its methods carry the
    workspace rather than assuming one. The split of responsibility is the point
    of the seam: the workflow decides *when* and *how many*, and the
    implementation decides what a runtime in a given state needs — installing a
    chart, dialing a pod, tearing one down — because all three of those are
    control-plane knowledge the engine has no business holding.

    Nothing here returns a channel, an endpoint or a credential. The engine
    worker dispatches tenant code through `ToolRuntime`; that this seam and that
    driver both end up talking to the same pod is a fact about the deployment,
    not a coupling the engine can see.
    """

    async def scan(self, *, limit: int) -> list[str]:
        """Workspaces whose runtime needs attention, most stale first: every row
        that is not `ready`, plus `ready` rows whose health report has aged out.
        Bounded by `limit`; the remainder stay actionable for the next tick."""
        ...

    async def reconcile(self, workspace_id: str) -> "RuntimeReconcileResult":
        """Apply this workspace's desired state, dial what is running, and write
        back what was observed. Idempotent: a repeated call on an unchanged
        runtime re-probes and reports `changed=False`, which is what makes the
        activity safe under at-least-once execution."""
        ...

    async def reconcile_egress(self) -> "EgressGatewayResult":
        """Render every workspace's egress policy into the shared gateway
        (D16 batch 5), and apply it if it changed.

        The one method here that takes no workspace, because the thing it
        actuates is deliberately shared: the gateway is one Envoy holding every
        tenant's allowlist, with a listener per workspace, and the listener's
        port is what identifies a tenant to it. Reconciling it per workspace
        would mean each apply rewriting the policy of every other one.

        Called once per tick, before the fan-out. A deployment with no gateway
        answers `applied=False` over an empty fleet rather than failing, the way
        every other seam here answers when the component it drives is absent."""
        ...


@runtime_checkable
class AppDeployments(Protocol):
    """D-RT10 (a): what makes a built App image actually run.

    Separate from `AppBuilder` because it answers a different question at a
    different time — the builder turns one published version into an image, and
    this makes the cluster hold a pod for every version a flow still pins. One
    call per tick, because the sweep converges on a desired set rather than
    reacting to events: a missed tick, a duplicated tick and a worker that died
    halfway all come right on the next one.

    Nothing about *how* a pod is made is visible here. The chart, its isolation
    floor and its NetworkPolicy live in the runtime repository, behind the
    control-plane implementation of this Protocol.
    """

    async def reconcile(self) -> "AppDeploymentReconcileResult":
        """Install what should be running, remove what should not, and say how
        much moved. A deployment with no chart configured answers zeroes."""
        ...


@runtime_checkable
class AppBuilder(Protocol):
    """D16 batch 6: Pipeline B's seam — what turns a published App version into
    an image the workspace's runtime can run.

    Swept by `AppBuildSweepWorkflow` in `tamtree-system`, so like
    `WorkspaceRuntimeReconciler` it reads across workspaces and its methods
    carry the workspace rather than assuming one.

    Nothing about *how* an image is made is visible here, and that is the point:
    the Dockerfile, the BuildKit address, the registry and the scanner all live
    in the runtime repository, behind the control-plane implementation of this
    Protocol. The engine decides when to build and how many at once; it holds no
    opinion about what an App image contains.
    """

    async def scan(self, *, limit: int) -> list["AppBuildTarget"]:
        """Versions Pipeline B should build, oldest publish first: everything
        `pending`, plus `building` rows whose builder went away mid-build.
        Bounded by `limit`; the rest stay actionable for the next tick."""
        ...

    async def collect(self) -> int:
        """Delete every App image nothing can run any more, fleet-wide, and
        answer how many went (D16 batch 6, REM-7).

        Swept on its own schedule rather than with the builds: it lists a whole
        registry catalog, and nothing downstream cares whether a superseded
        image lingers another hour. A deployment with no reaper answers 0 — the
        same "absent component" shape every other seam here takes."""
        ...

    async def build(self, workspace_id: str, version_id: str) -> "AppBuildResult":
        """Build one version and write down what was built.

        Idempotent under at-least-once execution: the implementation claims the
        row before building and a second caller finds nothing to claim, so a
        retried activity reports the version's current status rather than
        building it twice."""
        ...


@runtime_checkable
class StrandedRunScanner(Protocol):
    """R1 (architecture review F1): the `queued` runs a request process
    admitted but may have failed to start, read across workspaces for the
    tamtree-system sweep. Only `api` and `webhook` runs with no conversation:
    every other trigger is started by a durable workflow, which Temporal
    always resumes, and chat turns wait behind each other on purpose (the
    conversation-queue sweep owns those)."""

    async def stranded_runs(self, *, older_than_s: int, limit: int) -> list["StrandedRun"]: ...


@runtime_checkable
class ConversationQueueSweeper(Protocol):
    """Chat midturn message B4 (design §5): the recovery half of the
    conversation queue, swept in `tamtree-system`. The normal path is a turn's
    own `advance_conversation`; this finds the conversations it missed. Like
    `KbSyncScanner` it reads across workspaces, and every row it returns
    carries the workspace it belongs to."""

    async def expire_waiting(self, *, older_than_s: int, limit: int) -> list["ExpiredMessage"]:
        """Mark messages waiting longer than `older_than_s` `expired` and
        cancel their queued runs. Returns what expired."""
        ...

    async def stranded(self, *, older_than_s: int, limit: int) -> list["StrandedConversation"]:
        """Conversations with a message waiting longer than `older_than_s`,
        oldest first — whether or not their turn is still running; the sweep
        asks Temporal that."""
        ...

    async def recover(
        self, conversation: "StrandedConversation", *, temporal: "Client"
    ) -> str | None:
        """Run the advance for `conversation` against the pointer it was read
        with. Returns the run started, if any."""
        ...


class KbSyncScanner(Protocol):
    """P6.1 (D-K7) scheduled-re-sync seam: which knowledge bases are due for a
    re-sync, and which of their documents can actually be re-fetched.

    Split from `KbStore` because it is swept work rather than per-document
    lifecycle, and it answers across *all* workspaces — the sweep runs in
    `tamtree-system` with no tenant in scope, so this is the one knowledge seam
    whose methods do not take a `workspace_id`. Every row it returns carries
    the workspace it belongs to, and everything downstream re-scopes per
    document.

    **Re-syncability is the implementation's question, not this Protocol's.**
    A source is re-syncable when it can re-read its origin, which is a property
    of the registered `KnowledgeSource` — so the implementation resolves it
    rather than the sweep matching on a list of kinds. That is what lets a
    `connectors/` source be swept with no change to the engine (BC5).
    """

    async def scan_due(self, *, now: "datetime", limit: int) -> list["KbSyncDueKb"]:
        """Knowledge bases whose sync period has elapsed, most overdue first,
        each with the documents worth re-fetching. Bounded by `limit` KBs so a
        tick's size is predictable; the remainder stay due for the next one."""
        ...

    async def scan_stranded(
        self, *, now: "datetime", older_than_s: int, limit: int
    ) -> list["KbSyncDueKb"]:
        """Documents that look stranded: `pending` or `ingesting` with no change
        for `older_than_s`, in knowledge bases that can ingest (bound, not a
        draft). Knowledge indexing 1.4. Liveness is not decided here: the sweep
        re-dispatches each under its one ingest id, and Temporal refuses the
        start for any document whose ingest is still running."""
        ...

    async def mark_synced(self, *, now: "datetime", kbs: "Sequence[KbSyncDueKb]") -> int:
        """Stamp `last_synced_at`, returning how many rows were stamped.

        Called *after* the ingests are enqueued, deliberately: a sweep that
        died between the two re-enqueues the same documents next tick, and the
        content-hash skip makes that nearly free. Stamping first would instead
        lose a period's worth of freshness silently, which is the failure worth
        avoiding."""
        ...


class InMemoryFlowProvider:
    """Static flow source for tests, the CLI local runner, and goldens."""

    def __init__(self, flows: dict[tuple[str, int], FlowDefinition] | None = None) -> None:
        self.flows = dict(flows or {})

    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition:
        try:
            return self.flows[(flow_id, flow_version)]
        except KeyError as error:
            raise LookupError(f"no flow {flow_id!r} version {flow_version}") from error

    async def resolve_published(self, workspace_id: str, flow_id: str) -> "PublishedFlow | None":
        """The highest registered version stands in for "the published one";
        its `flow_type` picks the §6.11 queue (crews on `tq-crew`)."""
        from tamtree_engine.models import PublishedFlow
        from tamtree_engine.runtime import TQ_CREW, TQ_DEFAULT

        versions = [version for (fid, version) in self.flows if fid == flow_id]
        if not versions:
            return None
        version = max(versions)
        definition = self.flows[(flow_id, version)]
        task_queue = TQ_CREW if definition.flow_type == "crew" else TQ_DEFAULT
        return PublishedFlow(version=version, task_queue=task_queue)


class InMemoryResumeTokenStore:
    """`ResumeTokenStore` for the CLI local runner, goldens and tests. Keeps
    the tokens it minted (`token_for`) so a test can play the resume route's
    part without a database."""

    def __init__(self, *, base_url: str = "http://localhost:5173") -> None:
        self._base_url = base_url.rstrip("/")
        self.records: dict[str, ResumeTokenRecord] = {}
        self._tokens: dict[str, str] = {}
        # Mint time per token, for `sweep`; a test back-dates it directly.
        self.created: dict[str, datetime] = {}

    async def prepare(self, request: "ResumeTokenRequest") -> ResumeHandle:
        from tamtree_engine.models import ResumeTokenRecord

        token_id = str(uuid7())
        token = "rt_" + secrets.token_urlsafe(32)
        self._tokens[token_id] = token
        self.created[token_id] = datetime.now(UTC)
        self.records[token_id] = ResumeTokenRecord(
            token_id=token_id, status="prepared", **request.model_dump()
        )
        return ResumeHandle(
            token_id=token_id,
            url=f"{self._base_url}/webhook/resume/{token}",
            expires_at=request.expires_at,
        )

    async def prepare_wait(self, request: "ResumeTokenRequest") -> ResumeHandle:
        for token_id, record in self.records.items():
            if (
                record.purpose == "wait_webhook"
                and (record.run_id, record.step_prefix, record.node_id)
                == (request.run_id, request.step_prefix, request.node_id)
                and record.status in ("prepared", "suspended", "spent")
            ):
                return ResumeHandle(
                    token_id=token_id,
                    url=f"{self._base_url}/webhook/resume/{self._tokens[token_id]}",
                    expires_at=record.expires_at,
                )
        return await self.prepare(request)

    async def mark_suspended(
        self, workspace_id: str, token_id: str, state: dict[str, Any]
    ) -> str | None:
        record = self._own(workspace_id, token_id)
        if record is None or record.status not in ("prepared", "spent"):
            return None
        status = "suspended" if record.status == "prepared" else record.status
        self.records[token_id] = record.model_copy(update={"state": state, "status": status})
        return status

    async def revoke(self, workspace_id: str, token_id: str) -> None:
        record = self._own(workspace_id, token_id)
        if record is not None and record.status in ("prepared", "suspended"):
            self.records[token_id] = record.model_copy(update={"status": "revoked"})

    async def load(self, workspace_id: str, token_id: str) -> "ResumeTokenRecord | None":
        return self._own(workspace_id, token_id)

    async def sweep(
        self, *, prepared_before: datetime, expired_before: datetime, limit_per_workspace: int
    ) -> tuple[int, int, list[str]]:
        revoked: dict[str, int] = {}
        deleted: dict[str, int] = {}
        refs: list[str] = []
        for token_id, record in list(self.records.items()):
            ws = record.workspace_id
            if (
                record.status == "prepared"
                and record.purpose != "wait_webhook"
                and self.created[token_id] < prepared_before
                and revoked.get(ws, 0) < limit_per_workspace
            ):
                self.records[token_id] = record = record.model_copy(update={"status": "revoked"})
                revoked[ws] = revoked.get(ws, 0) + 1
            if record.expires_at < expired_before and deleted.get(ws, 0) < limit_per_workspace:
                del self.records[token_id]
                deleted[ws] = deleted.get(ws, 0) + 1
                if record.event_ref is not None:
                    refs.append(record.event_ref)
        return sum(revoked.values()), sum(deleted.values()), refs

    def token_for(self, token_id: str) -> str:
        return self._tokens[token_id]

    def _own(self, workspace_id: str, token_id: str) -> "ResumeTokenRecord | None":
        record = self.records.get(token_id)
        return record if record is not None and record.workspace_id == workspace_id else None


class InMemoryObjectStore:
    def __init__(self) -> None:
        self._json: dict[str, Any] = {}
        self._bytes: dict[str, bytes] = {}
        # T9.2: per-key last-write time so the GC TTL sweep has a clock. Tests
        # can back-date an entry via `set_mtime` to exercise the cutoff.
        self._times: dict[str, datetime] = {}

    async def put_json(self, key: str, value: Any) -> None:
        self._json[key] = value
        self._times[key] = datetime.now(UTC)

    async def get_json(self, key: str) -> Any | None:
        return self._json.get(key)

    async def put_bytes(self, key: str, data: bytes) -> None:
        self._bytes[key] = data
        self._times[key] = datetime.now(UTC)

    async def get_bytes(self, key: str) -> bytes | None:
        return self._bytes.get(key)

    async def stream_bytes(self, key: str) -> AsyncIterator[bytes]:
        data = self._bytes.get(key)
        if data is not None:
            yield data

    async def delete_prefix(self, prefix: str) -> None:
        for store in (self._json, self._bytes):
            for key in [k for k in store if k.startswith(prefix)]:
                del store[key]
                self._times.pop(key, None)

    async def iter_keys(self, prefix: str) -> AsyncIterator[tuple[str, datetime]]:
        for key in [*self._json, *self._bytes]:
            if key.startswith(prefix):
                yield key, self._times.get(key, datetime.now(UTC))

    async def delete(self, key: str) -> None:
        self._json.pop(key, None)
        self._bytes.pop(key, None)
        self._times.pop(key, None)

    async def presign_get(self, key: str, *, expires_s: int, download_name: str) -> str | None:
        # No out-of-process URL for an in-memory store — the caller proxy-streams.
        return None

    def set_mtime(self, key: str, when: datetime) -> None:
        """Test seam: back-date an object so the GC cutoff can be exercised."""
        self._times[key] = when


# One object-key segment (the text between two `/`). `:` is in the charset
# deliberately: step ids are namespaced with it — a loop pass is `{node}:{k}`
# (D-L5, see `PipelineWorkflow._run_loop`) and a crew delegation is
# `delegate:{turn}:{member}` — and those ids are what `step_output_key` /
# `nested_trigger_input_key` interpolate. Leaving `:` out silently made *every*
# Loop node unrunnable against a real backend (`FileObjectStore`/`S3ObjectStore`
# and the `WorkspaceObjectStore` fence all enforce this); only
# `InMemoryObjectStore`, which validates nothing, let the loop tests pass.
# `:` is a legal S3 key character and a legal POSIX filename character, and the
# only deploy/CI target is Linux (plus macOS for dev) — no Windows path exists.
# The traversal fence is unaffected: it rests on `/` splitting plus the
# `set(part) == {"."}` dot-segment check, neither of which `:` touches.
_KEY_SEGMENT = re.compile(r"^[A-Za-z0-9._:-]+$")

# The tenant root (`ws/{workspace_id}/…`) stays on the pre-`:` charset: nothing
# namespaces a workspace id with a colon, and keeping the fence's own root
# segment as strict as it has always been scopes the widening above to the
# step-id segments that actually needed it.
_WORKSPACE_ID = re.compile(r"^[A-Za-z0-9._-]+$")

# Download streaming chunk (R4): read/emit large objects a megabyte at a time
# rather than buffering the whole object in memory.
_STREAM_CHUNK_BYTES = 1024 * 1024


# Asks which of one workspace's asset prefixes still have an `assets` row:
# `(workspace_id, storage_keys) -> the keys that do`. The worker binds it to the
# engine DB role (`assets.live_asset_keys`); RLS scopes it to that workspace.
LiveAssetKeys = Callable[[str, Sequence[str]], Awaitable[set[str]]]

# Asks which of one workspace's runs may lose their scratch:
# `(workspace_id, run_ids, finished_before) -> the run ids that finished before
# that instant, or have no row`. A queued, running or parked run is never in the
# answer. Bound to the engine DB role (`assets.finished_run_ids`).
FinishedRunIds = Callable[[str, Sequence[str], datetime], Awaitable[set[str]]]

# An asset's bytes are written inside the transaction that inserts its row
# (`create_asset`), so a prefix with no row may only be waiting on a commit.
# Leave anything this young alone.
ASSET_ORPHAN_GRACE = timedelta(hours=24)


async def gc_orphan_binaries(
    store: "ObjectStore",
    *,
    now: datetime,
    ttl: timedelta,
    max_deletes: int | None = None,
) -> int:
    """T9.2: reclaim run-orphan scratch under `ws/{ws}/binary/{id}`. The
    scratch-only form of `gc_orphan_objects`; returns how many it deleted."""
    counts = await gc_orphan_objects(store, now=now, ttl=ttl, max_deletes=max_deletes)
    return counts.binaries


@dataclass(frozen=True)
class OrphanGcCounts:
    binaries: int = 0  # `ws/{ws}/binary/{id}` scratch objects deleted
    assets: int = 0  # `ws/{ws}/assets/{id}/` prefixes with no row, deleted
    run_binaries: int = 0  # `ws/{ws}/runs/{run}/binary/{id}` of finished runs, deleted


async def gc_orphan_objects(
    store: "ObjectStore",
    *,
    now: datetime,
    ttl: timedelta,
    max_deletes: int | None = None,
    live_asset_keys: LiveAssetKeys | None = None,
    asset_grace: timedelta = ASSET_ORPHAN_GRACE,
    finished_run_ids: FinishedRunIds | None = None,
) -> OrphanGcCounts:
    """T9.2: reclaim run-orphan scratch under `ws/{ws}/binary/{id}`, (AD1.1)
    asset bytes whose `assets` row is gone, and (AD2.3) run-scoped scratch
    under `ws/{ws}/runs/{run_id}/binary/{id}` once its run is long finished.

    The global layout (`ws/{ws}/binary/{uuid7}`) records no run, so that sweep
    is **TTL-based, not reference-traced**: delete only objects older than
    `ttl`. Nothing bounds how long a run may park (an approval with no timeout,
    a long Wait), so a parked run could lose scratch it still needs; AD2.1
    moved run writers under the run's folder for that reason, and the global
    prefix now only holds keys minted before the move (they age out) and keys
    written with no run.

    Run-scoped scratch is swept by run state instead: an object older than
    `ttl` whose run `finished_run_ids` reports as finished before `now - ttl`
    (or gone). A parked run is never reported, however old. With no
    `finished_run_ids` (a worker with no DB) run-scoped scratch is never touched.

    Asset prefixes are reference-traced: the row is the reference. A row delete
    commits before its bytes are dropped (the trash purge, privacy erase), and
    a failed `create_asset` commit leaves bytes with no row; either way the
    prefix outlives its row. A prefix is deleted when its newest object is
    older than `asset_grace` and `live_asset_keys` finds no row for it. With no
    `live_asset_keys` assets are never touched.

    Every kind is collected during the one listing, so the bucket is listed
    once. Operates on the raw store across all workspaces (a maintenance
    context); never touches anything else under `runs/`. `max_deletes` bounds
    each kind per sweep so a huge backlog is drained over several runs."""
    cutoff = now - ttl
    asset_cutoff = now - asset_grace
    binaries = 0
    # `ws/{ws}/assets/{id}` -> the newest mtime under it, grouped by workspace.
    asset_prefixes: dict[str, dict[str, datetime]] = {}
    # workspace -> run id -> scratch keys older than the TTL.
    run_scratch: dict[str, dict[str, list[str]]] = {}
    collect_more = live_asset_keys is not None or finished_run_ids is not None
    async for key, modified in store.iter_keys("ws/"):
        parts = key.split("/")
        if len(parts) < 4 or parts[0] != "ws":
            continue
        if parts[2] == "binary" and len(parts) == 4:
            if modified < cutoff and (max_deletes is None or binaries < max_deletes):
                await store.delete(key)
                binaries += 1
            if not collect_more and max_deletes is not None and binaries >= max_deletes:
                break
        elif parts[2] == "assets" and len(parts) >= 5 and live_asset_keys is not None:
            prefix = "/".join(parts[:4])
            seen = asset_prefixes.setdefault(parts[1], {})
            if prefix not in seen or modified > seen[prefix]:
                seen[prefix] = modified
        elif (
            parts[2] == "runs"
            and len(parts) == 6
            and parts[4] == "binary"
            and finished_run_ids is not None
            and modified < cutoff
        ):
            run_scratch.setdefault(parts[1], {}).setdefault(parts[3], []).append(key)

    run_binaries = 0
    if finished_run_ids is not None:
        for workspace_id, runs in run_scratch.items():
            run_ids = list(runs)
            for start in range(0, len(run_ids), _LOOKUP_BATCH):
                batch = run_ids[start : start + _LOOKUP_BATCH]
                for run_id in await finished_run_ids(workspace_id, batch, cutoff):
                    for key in runs.get(run_id, ()):
                        if max_deletes is not None and run_binaries >= max_deletes:
                            break
                        await store.delete(key)
                        run_binaries += 1

    assets = 0
    if live_asset_keys is not None:
        for workspace_id, prefixes in asset_prefixes.items():
            old = [p for p, newest in prefixes.items() if newest < asset_cutoff]
            for start in range(0, len(old), _LOOKUP_BATCH):
                batch = old[start : start + _LOOKUP_BATCH]
                live = await live_asset_keys(workspace_id, batch)
                for prefix in batch:
                    if prefix in live:
                        continue
                    if max_deletes is not None and assets >= max_deletes:
                        break
                    await store.delete_prefix(prefix + "/")
                    assets += 1
    return OrphanGcCounts(binaries=binaries, assets=assets, run_binaries=run_binaries)


# How many asset prefixes or run ids one DB lookup checks.
_LOOKUP_BATCH = 500


class ObjectStoreTenantError(ValueError):
    """A key handed to a `WorkspaceObjectStore` resolves outside its workspace
    prefix (`ws/{workspace_id}/…`): a traversal (`..`), an absolute escape, or
    a forged foreign-tenant key. Raised *before* any backend call, so a forged
    `storage_key` arriving in user-shaped item JSON (a Code node's output items
    are reconstructed into `Item`s, `binary` included) can never dereference
    another workspace's objects (`01-current-state.md` §6)."""


class WorkspaceObjectStore:
    """§10.3-style tenant wrapper around an `ObjectStore`, bound to one
    `workspace_id`. Every key it forwards must resolve under `ws/{ws}/…`;
    anything else raises `ObjectStoreTenantError` before the backend is
    touched.

    This is the structural counterpart to `TenantCheckpointer` for the object
    store: tenant isolation in the store was previously convention only (call
    sites interpolating the right `workspace_id`), so a forged
    `storage_key: ws/{other-ws}/binary/{id}` in a user-shapeable item would be
    read without complaint. Node execution dereferences caller-supplied keys
    (`get_binary(ref.storage_key)`), so the boundary must be structural.

    A wrapper, not a fork: it delegates to the composed backend (file/S3)
    through the `ObjectStore` protocol and never reaches around it, so backends
    still swap by config with no key rewrites."""

    def __init__(self, inner: ObjectStore, workspace_id: str) -> None:
        if not _WORKSPACE_ID.match(workspace_id) or set(workspace_id) == {"."}:
            raise ObjectStoreTenantError(f"invalid workspace id {workspace_id!r}")
        self._inner = inner
        self._workspace_id = workspace_id
        self._prefix = f"ws/{workspace_id}/"

    @property
    def workspace_id(self) -> str:
        return self._workspace_id

    def guard(self, key: str) -> str:
        """Validate `key` (or `storage_key`/prefix) belongs to this workspace
        and return it unchanged, else raise. Same per-segment charset rule as
        the backends (`FileObjectStore`/`S3ObjectStore`), plus the structural
        requirement that the first two segments are exactly `ws/{workspace_id}`.
        Public so a caller can validate a key it is about to hand elsewhere
        (e.g. before minting a `BinaryRef`)."""
        parts = key.split("/")
        if any(not _KEY_SEGMENT.match(part) or set(part) == {"."} for part in parts):
            raise ObjectStoreTenantError(f"invalid or traversing object key {key!r}")
        if len(parts) < 3 or parts[0] != "ws" or parts[1] != self._workspace_id:
            raise ObjectStoreTenantError(
                f"object key {key!r} resolves outside workspace {self._workspace_id!r}"
            )
        return key

    async def put_json(self, key: str, value: Any) -> None:
        await self._inner.put_json(self.guard(key), value)

    async def get_json(self, key: str) -> Any | None:
        return await self._inner.get_json(self.guard(key))

    async def put_bytes(self, key: str, data: bytes) -> None:
        await self._inner.put_bytes(self.guard(key), data)

    async def get_bytes(self, key: str) -> bytes | None:
        return await self._inner.get_bytes(self.guard(key))

    async def stream_bytes(self, key: str) -> AsyncIterator[bytes]:
        guarded = self.guard(key)  # tenant fence first, before any backend call
        inner_stream = getattr(self._inner, "stream_bytes", None)
        if inner_stream is not None:
            async for chunk in inner_stream(guarded):
                yield chunk
            return
        # Legacy backend without streaming: fall back to one whole-object chunk.
        data = await self._inner.get_bytes(guarded)
        if data is not None:
            yield data

    async def delete_prefix(self, prefix: str) -> None:
        await self._inner.delete_prefix(self.guard(prefix))

    async def iter_keys(self, prefix: str) -> AsyncIterator[tuple[str, datetime]]:
        # Tenant fence: only this workspace's own prefix may be listed. A listing
        # prefix conventionally carries a trailing slash (`ws/{ws}/binary/`),
        # which `guard` would read as an empty final segment, so validate the
        # slash-stripped form. Falls back to an empty iterator for a composed
        # backend without iter_keys.
        self.guard(prefix.rstrip("/") or prefix)
        inner_iter = getattr(self._inner, "iter_keys", None)
        if inner_iter is None:
            return
        async for key, modified in inner_iter(prefix):
            yield key, modified

    async def delete(self, key: str) -> None:
        guarded = self.guard(key)
        inner_delete = getattr(self._inner, "delete", None)
        if inner_delete is not None:
            await inner_delete(guarded)

    async def presign_get(self, key: str, *, expires_s: int, download_name: str) -> str | None:
        guarded = self.guard(key)  # tenant fence first, before any backend call
        inner_presign = getattr(self._inner, "presign_get", None)
        if inner_presign is None:
            return None
        url: str | None = await inner_presign(
            guarded, expires_s=expires_s, download_name=download_name
        )
        return url


class FileObjectStore:
    """§18.1 dev backend (`TAMTREE_OBJECT_STORE=file://…`): keys map straight
    onto paths under the root. Single-node only (A1) — API and worker must
    share the volume. Writes are atomic-rename so a concurrently reading
    process never sees a torn doc; `.json` / raw suffixes keep the two
    channels from colliding on one key."""

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str, suffix: str) -> Path:
        parts = key.split("/")
        if not parts or any(not _KEY_SEGMENT.match(part) or set(part) == {"."} for part in parts):
            raise ValueError(f"invalid object key {key!r}")
        return self._root.joinpath(*parts).with_name(parts[-1] + suffix)

    def _write(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    async def put_json(self, key: str, value: Any) -> None:
        self._write(self._path(key, ".json"), json.dumps(value).encode())

    async def get_json(self, key: str) -> Any | None:
        path = self._path(key, ".json")
        if not path.exists():
            return None
        return json.loads(path.read_bytes())

    async def put_bytes(self, key: str, data: bytes) -> None:
        self._write(self._path(key, ".bin"), data)

    async def get_bytes(self, key: str) -> bytes | None:
        path = self._path(key, ".bin")
        if not path.exists():
            return None
        return path.read_bytes()

    async def stream_bytes(self, key: str) -> AsyncIterator[bytes]:
        path = self._path(key, ".bin")
        if not path.exists():
            return
        with path.open("rb") as handle:
            while chunk := handle.read(_STREAM_CHUNK_BYTES):
                yield chunk

    async def delete_prefix(self, prefix: str) -> None:
        """Remove the whole subtree under `prefix` (keys are `/`-separated and
        map straight onto directories, so a run's payloads all live under one
        `ws/{ws}/runs/{run_id}/` directory). The prefix is validated the same
        way as a key so a traversal segment can never escape the root."""
        parts = [part for part in prefix.split("/") if part]
        if not parts or any(not _KEY_SEGMENT.match(part) or set(part) == {"."} for part in parts):
            raise ValueError(f"invalid object key prefix {prefix!r}")
        target = self._root.joinpath(*parts)
        if target.is_dir():
            shutil.rmtree(target)

    async def iter_keys(self, prefix: str) -> AsyncIterator[tuple[str, datetime]]:
        parts = [part for part in prefix.split("/") if part]
        if any(not _KEY_SEGMENT.match(part) or set(part) == {"."} for part in parts):
            raise ValueError(f"invalid object key prefix {prefix!r}")
        base = self._root.joinpath(*parts) if parts else self._root
        if base.is_dir():
            candidates: Iterable[Path] = base.rglob("*")
        elif parts and base.parent.is_dir():
            # A prefix is a string prefix, as on S3, not a directory name. A full
            # key (or a part of its last segment) names files *beside* it, stored
            # as `<key>.bin`/`<key>.json`, so `base` itself never exists. Listing
            # only an existing directory made every exact-key lookup come back
            # empty: a kept upload original read as gone, and a rebuild skipped
            # it (journey review, 2026-12-13). Look at the entries in the parent
            # whose names start with the last segment; the filter below decides.
            candidates = (
                found
                for entry in base.parent.iterdir()
                if entry.name.startswith(parts[-1])
                for found in ((entry,) if entry.is_file() else entry.rglob("*"))
            )
        else:
            return
        for path in candidates:
            if not path.is_file() or path.suffix not in (".json", ".bin"):
                continue
            rel = path.relative_to(self._root)
            # Reconstruct the logical key: path segments joined by "/", suffix
            # stripped (the `.json`/`.bin` channel marker is not part of it).
            logical = "/".join((*rel.parts[:-1], rel.stem))
            if logical.startswith(prefix):
                mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
                yield logical, mtime

    async def delete(self, key: str) -> None:
        for suffix in (".json", ".bin"):
            path = self._path(key, suffix)
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    async def presign_get(self, key: str, *, expires_s: int, download_name: str) -> str | None:
        # A local file has no shareable URL — the caller keeps proxy-streaming.
        return None

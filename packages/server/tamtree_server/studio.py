"""P2.6/P2.7/P3.1 studio flow surface (§11.2 `/api/flows…`, session auth):
draft persistence for the editor, draft test-runs, the run event stream as
SSE, per-node output reads for the output drawer, the executions list, and
the WS1 publish + activation lifecycle.

Lifecycle (§WS1 versioning): `draft_definition` is mutable; **publish** copies
it into an immutable `flow_versions` row and moves `active_version_id`; the
WS4 promotion gate is checked here once eval suites exist (P6/P7) — with no
gate-attached suites the gate passes vacuously. **Activate** turns the
published version's triggers on (registration seam in `triggers.py`); flows
without a published version cannot activate.

Draft test-run (§6.2): the current `flows.draft_definition` is snapshotted
into the object store under `draft_definition_key(ws, run_id)` — recorded on
the run as `input_ref` — and the run starts with `flow_version = 0`, so the
worker executes exactly what was tested even while the draft keeps changing.
An optional trigger payload is staged alongside it under
`trigger_input_key(ws, run_id)`, so a trigger-rooted draft can be tested with
real input instead of the empty item a payload-less manual run produces.

SSE (§6.10): `GET /api/runs/{id}/stream` serves the lifecycle stream with
`Last-Event-ID` replay (the Redis Stream entry ID is the SSE `id:`). Long-
finished runs whose stream has expired fall back to `GET …/steps` (§6.10
table row ⑥) — the stream endpoint caps its wait instead of hanging.

Unlike `/v1` (fixed bootstrap workspace until SEC-A5), every handler here
scopes to the session's workspace: the RLS GUC is set per-transaction and
each query also filters by `workspace_id` (belt and braces).
"""

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import (
    TERMINAL_STATUSES,
    TQ_CREW,
    TQ_DEFAULT,
    TQ_IO,
    FlowValidationError,
    ObjectStoreTenantError,
    PipelineWorkflow,
    PollSampleInput,
    PollSampleOutcome,
    PollSampleWorkflow,
    RunInput,
    RunOptions,
    ScopedPlan,
    StepMock,
    StepTestOutcome,
    StepTestRun,
    StepTestWorkflow,
    WorkspaceObjectStore,
    compute_execution_order,
    draft_definition_key,
    pin_output_doc,
    run_options_key,
    step_output_key,
    trigger_input_key,
)
from tamtree_engine.activities.pipeline import (
    CREW_NODE_TYPES,
    LOOP_NODE_TYPES,
    SUBFLOW_NODE_TYPES,
    SUBWORKFLOW_TRIGGER_TYPES,
)
from tamtree_engine.digest import digest_settings_from_config, release_due_at
from tamtree_engine.step_overrides import apply_step_overrides
from tamtree_kernel import FlowDefinition, WorkspaceContext
from tamtree_kernel.contract import answer_text, output_schema
from tamtree_kernel.errors import TamtreeRunError
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import Item, ToolLimits, ToolSpec

from tamtree_server.agent_pins import agent_pins, strip_agent_pins
from tamtree_server.assets_api import _content_disposition
from tamtree_server.audit import record_audit
from tamtree_server.auth import WorkspaceDep, require_workspace
from tamtree_server.authz import (
    Authz,
    AuthzDep,
    MaybeAuthzDep,
    flow_filter,
    folder_filter,
    require_on,
    resolve_ref,
)
from tamtree_server.bench_agent import (
    ExplainIn,
    ExplainOut,
    ProposeIn,
    ProposeOut,
    explain_messages,
    parse_proposal,
    propose_messages,
)
from tamtree_server.child_flows import unpublished_child_flows, unpublished_children_message
from tamtree_server.code_gen import (
    CodeGenIn,
    CodeGenOut,
    apply_redactor,
    build_messages,
    parse_reply,
    redact_sample,
)
from tamtree_server.code_packages import sync_code_packages
from tamtree_server.code_run import (
    CodeTestIn,
    CodeTestOut,
    build_editor_scope,
    resolve_inputs,
    sanitize_error,
    strip_control,
    variable_defaults,
)
from tamtree_server.crew_member_agents import materialize_blank_members
from tamtree_server.declarative_extensions import declarative_trigger_specs_on
from tamtree_server.deps import workspace_tx
from tamtree_server.digests import (
    active_digests,
    cancel_digest_workflows,
    delete_digest_items,
    digest_names_in,
    release_digest_now,
    resume_digest_workflows,
    waiting_digest_keys,
)
from tamtree_server.draft_history import DraftSource, check_draft_base, record_draft_revision
from tamtree_server.edit_lock import (
    SESSION_HEADER,
    EditLock,
    acquire_edit_lock,
    check_edit_lock,
    read_edit_lock,
    release_edit_lock,
    take_over_edit_lock,
)
from tamtree_server.events import run_sse_frames
from tamtree_server.expression_preview import PreviewIn, PreviewOut, preview_fields
from tamtree_server.expression_preview import item_json as preview_item_json
from tamtree_server.flow_refs import check_flow_references
from tamtree_server.keyset import (
    after_predicate,
    decode_cursor,
    decode_numeric_cursor,
    encode_cursor,
    encode_numeric_cursor,
    keyset,
)
from tamtree_server.publishing import dispatch_promotion, stage_publish
from tamtree_server.ratelimit import KeyLimits, RateLimited
from tamtree_server.run_admission import NewRun, RunAudit, admit_run, start_run
from tamtree_server.run_cascade import RunsDeleted, reclaim_run_objects
from tamtree_server.run_plan import (
    PlanGateOut,
    PlanStepOut,
    RecordedStep,
    RunPlanError,
    TargetDescriber,
    plan_steps,
    recorded_facts,
    resolve_run_options,
    start_gate,
    start_gates,
)
from tamtree_server.schema_gen import (
    SchemaGenIn,
    SchemaGenOut,
    build_schema_messages,
    parse_schema_reply,
)
from tamtree_server.settings import Settings
from tamtree_server.step_contract import (
    StepContractOut,
    observed_items,
    resolve_step_contract,
)
from tamtree_server.step_test import (
    EPHEMERAL_ROLES,
    StepTestIn,
    StepTestOut,
    StepTestStepOut,
    ancestor_ids,
    stage_step_test,
)
from tamtree_server.telemetry import run_trace_id_hex
from tamtree_server.triggers import (
    TRIGGER_NODE_KINDS,
    deregister_flow_triggers,
    preview_schedule_times,
    register_flow_triggers,
    trigger_config_payload,
)
from tamtree_server.trust import TRUST_STATUSES
from tamtree_server.usage_ledger import NS_CODEGEN, NS_SCHEMA_INFER, NS_STEP_TEST, record_usage
from tamtree_server.usage_ledger import node_id as node_id_for
from tamtree_server.v1 import (
    DEFAULT_PAGE_LIMIT,
    EVENTS_DEFAULT_LIMIT,
    EVENTS_MAX_LIMIT,
    MAX_PAGE_LIMIT,
    ApiError,
    ConversationCreate,
    ConversationMessageAccepted,
    ConversationOut,
    DepsDep,
    FlowPublishIn,
    FlowValidationApiError,
    MessageAccepted,
    MessageIn,
    RunDecisionIn,
    RunEventOut,
    RunOut,
    RunOutputOut,
    StepOut,
    TurnRetryAccepted,
    V1Deps,
    _check_skill_attachments,
    _page_query,
    _run_out,
    cancel_run,
    check_budget,
    check_compute_entitlements,
    check_concurrency,
    create_conversation,
    post_conversation_message,
    post_conversation_turn_retry,
    post_run_decision,
    read_run_events,
    read_run_output,
    run_list_predicates,
    validate_definition_for_workspace,
)
from tamtree_server.version_cleanup import apply_version_cleanup, plan_version_cleanup
from tamtree_server.webhook_capture import (
    arm_capture,
    capture_url,
    read_capture,
    release_capture,
)

__all__ = ["studio_flows_router"]

studio_flows_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

logger = logging.getLogger(__name__)


#: One transaction carrying the session workspace's RLS context. Lives in
#: `deps` so the webhook can use it without this module (MO7); kept under its
#: old name here for the routers that import it (D7).
_tx = workspace_tx


# -- schemas ----------------------------------------------------------------


class StudioFlowCreate(BaseModel):
    name: str
    flow_type: Literal["pipeline", "crew"] = "pipeline"
    definition: FlowDefinition
    description: str | None = None
    #: authz A6 (Q3): file the new flow in a folder. Required of a principal
    #: holding `draft:flows` on some projects only, since an unfiled flow is
    #: visible only to workspace-wide holders.
    folder_id: str | None = None


class StudioFlowUpdate(BaseModel):
    name: str | None = None
    definition: FlowDefinition | None = None
    description: str | None = None
    # DP-B/B4: saving a hand-edit to a `managed_by: code` flow requires an explicit
    # override — the repo is its source of truth, so the studio confirms first.
    override_managed: bool = False
    #: C3: the draft revision this edit started from (`draft_revision_id` as
    #: last seen). Sent: a definition save is refused 409 `stale_draft` when
    #: someone else has written the draft since. Omitted: not checked.
    base_revision_id: str | None = None


class StudioTestRunIn(BaseModel):
    """Optional test-run body (P3.4): run from this node instead of the whole
    flow — everything upstream must be covered by pinned outputs. `simulate`
    (P7.4) is the editor "Preview run": the same mode eval case runs use —
    side-effecting tools return mocks and every call is recorded, so a
    preview can never fire a real side effect.

    `input` is the trigger payload, in the same shape `/v1 …/run` takes: one
    JSON object becomes the trigger's single item, so `{{ $json['topic'] }}`
    resolves in the editor exactly as it does on a triggered run. It is run
    state, not flow state — it is staged per run and never enters the draft
    definition (that is what `pinned_data` is for)."""

    start_node_id: str | None = None
    simulate: bool = False
    input: dict[str, Any] | None = None
    # Step Workbench 1.2: `step` runs the start step and whatever unknown
    # upstream feeds it, nothing downstream; `from` ("Continue from here")
    # adds everything downstream. Omitted with a start step means `from`,
    # the old "Run from here".
    scope: Literal["flow", "step", "from"] | None = None
    # 1.3: "Test with run #X": steps the scope does not run take that run's
    # recorded outputs, every port intact, and `$vars` starts from its
    # snapshot. The new run records the lineage (`replay_of_run_id`).
    source_run_id: str | None = None
    # 1.5 (D8, O3): `dry_run` is the test mode menu's Dry run — side-effecting
    # steps not in `live` build their request and skip the call, or are
    # refused when they cannot. Off (a plain test run, or Send for real), they
    # run for real, and the run plan names them so the editor confirms first.
    dry_run: bool = False
    live: list[str] = Field(default_factory=list)
    # 4.1: a test case of this flow as the data source — its mocks, trigger
    # items (the run's input), variables and live list.
    case_id: str | None = None
    # resume-plan R5: the run panel's row choices. `rerun` runs a step although
    # the source run recorded it (or a case pins it); `stop_before` ends the run
    # cleanly before a step after the start.
    rerun: list[str] = Field(default_factory=list)
    stop_before: list[str] = Field(default_factory=list)


class FlowTagOut(BaseModel):
    id: str
    name: str


class EditLockHolder(BaseModel):
    user_id: str
    name: str | None = None


class EditLockOut(BaseModel):
    """Version clarity C2a: who holds a flow's edit lock. `held` says whether
    the *calling* tab does (on the lock routes; on `GET /flows/{id}` it reads
    the `X-Tamtree-Edit-Session` header when one is sent). `stale` means the
    holder stopped renewing: anyone may take over."""

    held: bool
    holder: EditLockHolder | None = None
    acquired_at: datetime | None = None
    renewed_at: datetime | None = None
    stale: bool = False


def _edit_lock_out(lock: EditLock | None, *, held: bool) -> EditLockOut:
    if lock is None:
        return EditLockOut(held=held)
    return EditLockOut(
        held=held,
        holder=EditLockHolder(user_id=lock.user_id, name=lock.user_name),
        acquired_at=lock.acquired_at,
        renewed_at=lock.renewed_at,
        stale=lock.stale,
    )


#: The editor tab's session id (C2a). Absent on writes that have no editor tab.
EditSessionDep = Annotated[str | None, Header(alias=SESSION_HEADER, max_length=100)]


class StudioFlowSummary(BaseModel):
    """A flow as a list shows it: everything `StudioFlowOut` carries except the
    draft definition, which can be large and which no list renders (R13). The
    list's one use of it, the step count, is sent as `step_count`.

    `publish_status` reflects the latest version's promotion state (P7.5):
    `idle` (published/none), `pending_gate` (a publish is running its gate),
    or `blocked` (the last publish attempt failed its gate). The per-suite
    breakdown lives on `GET /flows/{id}/publish-status`."""

    id: str
    name: str
    flow_type: Literal["pipeline", "crew"]  # the flow_kind enum
    #: R13: nodes in the draft (0 before the first save).
    step_count: int = 0
    published_version: int
    is_active: bool
    publish_status: Literal["idle", "pending_gate", "blocked"] = "idle"
    # P9.2/§WS2: does this flow carry a Sub-workflow Trigger, i.e. can a parent
    # run it as a Run Sub-workflow target or a Loop body? Read from the
    # published definition when there is one, else the draft (see `_FLOW_SELECT`).
    has_subworkflow_trigger: bool = False
    # Workflow-v3 phase 2 (T2.2): the ids of the flows this one runs as children
    # (Loop bodies, Run Sub-workflow targets, Crews), so `/flows` can nest them
    # under their parent. Draft-first, deliberately unlike the flag above — see
    # `_SUB_WORKFLOW_IDS`. Ids of deleted flows are not filtered out here; the
    # listing tolerates a dangling id rather than paying for a join.
    sub_workflow_ids: list[str] = []
    # Origin of an installed template flow (A3). None for hand-built drafts
    # and for imports that predate `template_installs`. Sibling flows that
    # share `template_install_id` nest together on `/flows`.
    template_install_id: str | None = None
    template_package_name: str | None = None
    folder_id: str | None = None  # flow organization (P9.3)
    description: str | None = None  # EntityCard's description slot (listing conformance)
    tags: list[FlowTagOut] = []
    # DP-B/B4: "code" ⇒ compiled from a code project; the editor shows a banner and
    # requires an explicit override before saving hand-edits. None = studio-managed.
    managed_by: Literal["code"] | None = None
    created_at: datetime
    updated_at: datetime
    #: C2a: the flow's edit lock — on `GET /flows/{id}` only; `None` elsewhere.
    edit_lock: EditLockOut | None = None
    #: C3: the newest draft revision — what an editor's next save names as its
    #: `base_revision_id`. `None` before the flow's first recorded write.
    draft_revision_id: str | None = None


class StudioFlowOut(StudioFlowSummary):
    """A flow as the editor sees it: the summary plus the mutable draft, the
    published version number (0 = never published) for the eval-gate status
    line and the activation state for the Active toggle."""

    definition: dict[str, Any] | None


class GateResultOut(BaseModel):
    """One suite's contribution to a publish gate (P7.5)."""

    suite_id: str
    suite_name: str
    threshold: float
    score: float | None = None
    run_status: str  # eval_runs.status: queued|running|succeeded|failed
    passed: bool | None = None  # None until the eval run finishes


class PublishStatusOut(BaseModel):
    """Detailed gate status of a flow's latest version (P7.5): drives the
    editor's publish banner while a gate runs and after it passes/blocks."""

    version: int
    status: Literal["none", "pending_gate", "published", "blocked", "archived"]
    eval_score: float | None = None
    gates: list[GateResultOut] = []


class TriggerHealthOut(BaseModel):
    """One registered trigger's health (P12.2 TR10e): how its last fire went,
    how many it has had, and — for the time-based kinds — when the next one is
    due. `last_sample` is the first item of the last successful fire; it also
    feeds the P10.19 data pills, so node-1 can offer real fields.

    `next_fire_at` is None whenever Temporal cannot be asked: the health
    surface degrades to "not known", never to an error (I8)."""

    trigger_id: str
    kind: str
    node_id: str | None = None
    enabled: bool
    last_fire_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None
    fired_count: int = 0
    filtered_count: int = 0
    next_fire_at: datetime | None = None
    last_sample: Any | None = None


class TriggerHealthPage(BaseModel):
    items: list[TriggerHealthOut] = []


class TriggerAttentionOut(BaseModel):
    """One enabled trigger currently in error, named by its flow — the payload
    for the workspace-level "needs attention" surface (Runs page). Carries the
    flow name and the already-sanitized `last_error` (LL6) so an owner learns a
    workflow stopped triggering without opening each flow's editor."""

    trigger_id: str
    flow_id: str
    flow_name: str
    kind: str
    node_id: str | None = None
    last_fire_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None


class TriggerAttentionPage(BaseModel):
    items: list[TriggerAttentionOut] = []


class PromotionGateIn(BaseModel):
    threshold: float = 0.9


class PromotionGateOut(BaseModel):
    suite_id: str
    suite_name: str
    threshold: float


class PromotionGatePage(BaseModel):
    items: list[PromotionGateOut]


class FlowVersionOut(BaseModel):
    """One immutable `flow_versions` row, as the version-history view sees it
    (P9.1). `active` marks the row `flows.active_version_id` points at."""

    version: int
    status: Literal["pending_gate", "published", "blocked", "archived"]
    eval_score: float | None = None
    published_by: str | None = None
    published_by_name: str | None = None  # resolved from users (P9.3)
    published_at: datetime
    created_at: datetime
    active: bool
    #: Version clarity C1: the publisher's "What changed?", when they said.
    note: str | None = None


class FlowVersionDetailOut(FlowVersionOut):
    """A single version plus its frozen definition (drives the diff view)."""

    definition: FlowDefinition


class FlowVersionPage(BaseModel):
    items: list[FlowVersionOut]
    #: Version clarity D2, only when the request pages (`limit`): the live
    #: version and the newest one, whatever the filter, so the two rows an
    #: author looks for first never scroll away. They are left out of `items`.
    pinned: list[FlowVersionOut] = Field(default_factory=list)
    #: The `before` that fetches the next, older page; `None` on the last one.
    next_before: int | None = None


class DraftRevisionOut(BaseModel):
    """One `flow_draft_revisions` checkpoint, as Draft history lists it.
    `updated_at` moves while an editor checkpoint is still open. `summary` is
    `draft_history.summarize`'s change list against the revision before."""

    id: str
    source: Literal[
        "editor", "restore", "rollback", "proposal", "push", "import", "baseline", "api"
    ]
    author_id: str | None = None
    author_name: str | None = None
    summary: dict[str, Any] = {}
    restored_from: str | None = None
    created_at: datetime
    updated_at: datetime


class DraftRevisionDetailOut(DraftRevisionOut):
    """A revision plus the full draft it holds (the diff view's data source)."""

    definition: FlowDefinition


class DraftPublishMarkerOut(BaseModel):
    """A publish that falls inside the listed revisions' span, so the list can
    say "Published as v7" between them. Read from `flow_versions`."""

    version: int
    status: Literal["pending_gate", "published", "blocked", "archived"]
    published_at: datetime


class DraftRevisionPage(BaseModel):
    items: list[DraftRevisionOut]
    published: list[DraftPublishMarkerOut] = []
    next_cursor: str | None = None


class DraftRestoreIn(BaseModel):
    # A restore is a hand edit: a code-managed flow needs the B4 override.
    override_managed: bool = False


class DraftRestoreStepIn(DraftRestoreIn):
    node_id: str


class StudioFlowPage(BaseModel):
    items: list[StudioFlowSummary]
    #: R13: set when `limit` cut the page short; pass it back as `cursor`.
    next_cursor: str | None = None


class FlowRollupEntry(BaseModel):
    """One flow's window figures, for the `/flows` listing's stat strip,
    sparklines and "most run"/"highest spend" sorts (listing conformance)."""

    flow_id: str
    runs: int
    runs_by_day: list[int]
    last_run_at: datetime | None = None
    spend_usd: float
    failed_runs: int


class FlowRollupTotals(BaseModel):
    flows_total: int
    added_this_month: int
    runs: int
    runs_prev: int
    avg_run_ms: float | None = None
    spend_usd: float
    spend_prev: float


class FlowRollup(BaseModel):
    window_days: int
    totals: FlowRollupTotals
    items: list[FlowRollupEntry]


class StudioStepOut(StepOut):
    """A step as the run-detail timeline needs it (OB-T5).

    Extends the `/v1` `StepOut` rather than widening it: the public contract is
    frozen, and everything added here is studio chrome.

    Two of these fields are derived, because `run_steps` does not store what the
    UI wants:

    * **`started_at`/`finished_at`** — the table keeps `duration_ms` and no
      timestamps of its own (`record_step` writes the row once, after the step
      is over, so `updated_at` *is* the finish). The start is that finish minus
      the duration, and is `None` when the duration is — a bar whose width was
      never measured must not be drawn.
    * **`model`/`provider`** — read from `usage_ledger`, keyed by the same
      `(run_id, node_id)`. It is the only row that carries *both*: `run_steps`
      has a `model` column (written since the Router-poisoning fix; NULL on
      every row recorded before it) and no `provider` column at all. Reading
      the ledger for the pair keeps old runs rendering exactly as they did.

    S1/S2 add the four fields the run tree is built from. Each is optional, for
    one reason: a run recorded before they shipped has no value to give, and the
    tree must render it degraded rather than refuse to render it or invent a
    zero. `items_in`/`items_out` are `None` for *unmeasured* and `0` for a
    measured nothing, and the tree draws `—` and `0` differently.

    Note what is deliberately **not** here: a child-run id. A sub-flow, a
    crew-as-node and each loop pass share their parent's `run_id` and namespace
    their rows with a dot-terminated prefix (`RunInput.step_prefix`, P4.10), so
    `node_id` on those rows is already the qualified path — `enrich.format`,
    `batch:3.send`. A whole run tree, nesting and all, therefore arrives in one
    response from this one endpoint; there is nothing to link out to and no
    second fetch to make.
    """

    tokens_in: int
    tokens_out: int
    #: T9: `None` is *not priced* — the step spent tokens and no rung of the
    #: ladder could put a number on them. It is not the same as `0.0`, which
    #: since T5 means a genuinely free call, and coercing the first to the
    #: second here is the bug this subproject exists to kill, one layer out.
    cost_usd: float | None
    #: Which rung priced it — `billed`, `listed`, `free`, `catalog`,
    #: `unpriced`, or `None` for a row written before T8. The UI renders a
    #: catalog price as `~$0.0134` and an unpriced one as `—`.
    cost_source: str | None
    model: str | None
    provider: str | None
    started_at: datetime | None
    finished_at: datetime | None
    iteration: int | None
    items_in: int | None
    items_out: int | None
    ports: dict[str, int] | None
    # §6.7: the run's `$vars` at the end of this step, as a snapshot. Same
    # optionality rule as the counts above and for the same reason — `None` is
    # *never captured* (a pre-P4a run, or a row still in its opening `running`
    # state) and `{}` is a measured "this flow declares no variables". The pane
    # renders those two differently, so the endpoint must not flatten them.
    variables: dict[str, Any] | None
    # D16 (F): the step's captured stdout, in order — what a Code or App step
    # printed, which until now reached only the worker's log. Same optionality
    # rule as everything above: `None` is never captured (a pre-D16 run, the
    # opening `running` state, or a node with no authored code to print), `[]`
    # is a measured nothing, and the pane renders those differently.
    logs: list[str] | None
    # 2.8.0 (B2): what the step found about its input — see `v1.StepOut.findings`.
    findings: list[dict[str, Any]] | None = None
    #: `executed`, or `pinned` when the step replayed pinned data and never
    #: ran — its zero cost then means "not re-run in this run", not "free".
    origin: str = "executed"
    #: resume-plan R6: a precompleted step's stand-in (`recorded`, `case`,
    #: `pinned`), the run a recording came from, and whether it was reused
    #: although the step or its input had changed. Studio-only, like `origin`.
    source: str | None = None
    source_run_id: str | None = None
    stale: bool = False


class StudioStepPage(BaseModel):
    items: list[StudioStepOut]


class RunEventPage(BaseModel):
    items: list[RunEventOut]
    next_after_seq: int | None


class RunEventPayloadOut(BaseModel):
    """OB-T2: the captured prompt and response behind one `llm_call` event —
    the ground truth when you are debugging why an agent said something
    strange. `truncated` marks a body that exceeded the capture size cap."""

    seq: int
    model: str
    provider: str
    truncated: bool
    messages: list[dict[str, Any]]
    completion: dict[str, Any]


class ErrorDetailsOut(BaseModel):
    """D-E8 (T3.2b): the operator's capture behind a failed run — the exact
    payload the tenant-facing banner replaced with a sentence and a reference.

    Served **only** where `TAMTREE_SHOW_ERROR_DETAILS` is set, and only then
    because the flag's documented meaning is "whoever can open this page is the
    operator". It is a separate model from `RunError` on purpose: nothing here
    is ever part of the run resource, it is a join the deployment opted into.
    """

    ref: str
    captured_at: datetime
    activity: str | None
    attempt: int
    exception_class: str
    #: The *raw* exception text — the sentence on the banner is not this.
    message: str
    traceback: str
    context: dict[str, Any]


class StudioRunOut(RunOut):
    """A run as the executions list sees it: `RunOut` plus the flow's name,
    how the run started, and how many steps have been recorded so far.

    The usage rollup (OB-T5) is the run row's own, written by
    `record_run_status` in the terminal transition — server truth beats summing
    steps on the client, which would drift the moment steps are paginated. It
    reads zero until the run ends, which is why the header falls back to the
    step sum while a run is still going.
    """

    flow_name: str
    # Redeclared from `RunOut` as *required*: `/v1` defaults them so pre-A1
    # clients keep parsing, while the studio has always been guaranteed them.
    trigger_type: str
    step_count: int
    tokens_in: int
    tokens_out: int
    total_cost_usd: float
    # `pinned_steps` / `metered_steps` / `unpriced_steps` (why a zero cost is
    # zero) moved onto `RunOut` in engine API batch B: an app reading
    # `total_cost_usd == 0` faces the same ambiguity the studio did.
    # OB2-T8: the worst thing the guardrails did to this run. On the Studio
    # model, not `RunOut`: `/v1` is append-only (ADR "/v1 is append-only, not
    # frozen"), so anything added there is a promise kept forever — and this
    # is guardrail-internals vocabulary that will still churn.
    trust_status: str
    # OB2-T14: the run's OTel trace id, so a vendor deep link can be built
    # without the browser re-deriving sha256(run_id) — one implementation of
    # the id scheme, on the server that mints it. Studio-only on its own
    # merits: an OTel id is nothing a tenant's integration can act on.
    trace_id: str
    # D-E8: null everywhere but the run-detail read of a deployment that set
    # `TAMTREE_SHOW_ERROR_DETAILS`. The executions list never fills it — a
    # traceback per row is not triage, and the list is not where anyone reads
    # one. Never on `/v1`: it is a deployment-local debugging affordance, not
    # an integration surface.
    error_details: ErrorDetailsOut | None = None
    # Step Workbench 1.3: the run this one replays earlier steps from, and how
    # (`step` / `from`, at `replay_step`). Studio-only: lineage vocabulary that
    # may still change, and `/v1` is append-only.
    replay_of_run_id: str | None = None
    replay_scope: str | None = None
    replay_step: str | None = None
    # Chat run grouping A1: a chat run is one *turn* of its conversation, and
    # `turn` is its 1-based position among **all** that conversation's runs —
    # never among the rows a filter left, or "Turn 3" would renumber whenever
    # someone filtered. A run, not a message: a turn parked on
    # `awaiting_human` takes several messages. Both null on a pipeline run.
    conversation_id: str | None = None
    turn: int | None = None


class StudioTestRunOut(StudioRunOut):
    """A started editor run plus the plan it runs (Step Workbench 1.2): every
    step and how it gets its output, the same answer `POST …/run-plan` gives
    before the run is started."""

    plan: list[PlanStepOut] = Field(default_factory=list)


class StudioRunPlanOut(BaseModel):
    plan: list[PlanStepOut]
    # continue-gating D1/D8: why the asked-for start can't run without running
    # a step before it (null when it can, or when the run has no start), and
    # every step Start at would gray out with its reason.
    blocked: PlanGateOut | None = None
    starts: list[PlanGateOut] = Field(default_factory=list)


class StudioRunPage(BaseModel):
    items: list[StudioRunOut]
    next_cursor: str | None


class StudioConversationGroupOut(BaseModel):
    """A conversation's turns folded into one row of the grouped list (chat
    run grouping A2). `matching_turns` is how many turns the list's filters
    matched — the conversation is listed when any one does (O1) — and equals
    `turns` when nothing is filtered. `latest` is the latest turn *overall*,
    not the latest match, so its status says how the chat stands now."""

    conversation_id: str
    flow_id: str
    flow_name: str
    turns: int
    matching_turns: int
    failed_turns: int
    first_at: datetime
    last_active_at: datetime
    latest: StudioRunOut
    # The chat's first message, cut to 120 characters: its name in the editor's
    # history picker. None when it has none kept as text (an offloaded payload,
    # or a chat from before `conversation_messages`).
    title: str | None = None
    # The widget visitor the chat belongs to; None for a chat started in the
    # editor (or over the API). The editor's history picker lists only those,
    # whichever version they ran on: a published crew's test chat runs on its
    # published version, not the draft.
    end_user_id: str | None = None
    total_cost_usd: float
    tokens_in: int
    tokens_out: int
    # Conversation debugging F5. Turns the guardrails acted on (any trust
    # status above `clean`), beside `failed_turns`.
    flagged_turns: int = 0
    # What the lead last said to the person in the latest turn (B1's `said`
    # think), cut to 120 characters. None while that turn is still going, when
    # it ended without a reply, or for a run from before B1.
    last_reply: str | None = None
    # Conversation debugging L3: turns whose newest rating (a builder's or an
    # end user's) is a thumb up (4 or 5) or down (1 or 2).
    rated_up: int = 0
    rated_down: int = 0
    # run-detail-usefulness C3: why `total_cost_usd` is what it is, summed over
    # every turn — the counts `StudioRunOut` carries for one run. A zero with no
    # `metered_steps` ran nothing that reports usage; `unpriced_steps` made calls
    # nobody could price, so the total is a floor.
    pinned_steps: int = 0
    metered_steps: int = 0
    unpriced_steps: int = 0
    # run-detail-usefulness N4: the turns' steps (run_steps rows, as each run's
    # `step_count`) and wall clock (finished turns only), summed.
    step_count: int = 0
    duration_ms: int = 0


class StudioRunGroupItem(BaseModel):
    """One row of `GET /api/runs/grouped`: a run that belongs to no
    conversation (`kind = "run"`, `run` set) or a whole conversation
    (`kind = "conversation"`, `conversation` set)."""

    kind: Literal["run", "conversation"]
    run: StudioRunOut | None = None
    conversation: StudioConversationGroupOut | None = None


class StudioRunGroupPage(BaseModel):
    items: list[StudioRunGroupItem]
    next_cursor: str | None


class StudioTranscriptEntry(BaseModel):
    """One line of a conversation's transcript (A7), tagged with the turn it
    belongs to. `user` is a person's message (`human_message`, so an approval
    verdict sets `decision`); `question` is the crew asking, mid-turn
    (`awaiting_human`, `question_kind` input or approval); `answer` is the
    turn's output; `error` is how a failed turn broke; `notice` is any other
    ending (a cancel). `seq` orders entries within a turn and is null on the
    ending, which always comes last."""

    run_id: str
    turn: int
    kind: Literal["user", "question", "answer", "error", "notice"]
    text: str
    seq: int | None = None
    created_at: datetime | None = None
    decision: str | None = None
    question_kind: str | None = None
    #: 5.7: on an `answer`, the passages its `[n]` markers cite, as the
    #: turn's output kept them (number, title, link, page, snippet; never
    #: the passage text). `None` on every other line, and on an older turn.
    citations: list[dict[str, Any]] | None = None


class StudioConversationOut(BaseModel):
    """`GET /api/conversations/{id}` (A7): a whole chat to read as one.

    `turns` and `transcript` are one page — the newest `CONVERSATION_PAGE`
    turns before `before_turn`, oldest first — and `next_before_turn` asks
    for the page before it. The totals are over **every** turn. A turn in
    `trimmed_run_ids` has no transcript events left (trace retention, or an
    erasure): its answer may survive in its output, but its messages are gone.
    """

    conversation_id: str
    flow_id: str
    flow_name: str
    created_at: datetime
    last_active_at: datetime
    end_user_id: str | None
    end_user_name: str | None
    # The editor's "Chat as a customer" preview (§6.8): fixed when the chat is
    # created, so a panel reopening it shows the channel it really runs on.
    preview_untrusted: bool = False
    turn_count: int
    failed_turns: int
    total_cost_usd: float
    tokens_in: int
    tokens_out: int
    # run-detail-usefulness C3: why `total_cost_usd` is what it is, summed over
    # every turn — the counts `StudioRunOut` carries for one run. A zero with no
    # `metered_steps` ran nothing that reports usage; `unpriced_steps` made calls
    # nobody could price, so the total is a floor.
    pinned_steps: int = 0
    metered_steps: int = 0
    unpriced_steps: int = 0
    # run-detail-usefulness N4: the turns' steps (run_steps rows, as each run's
    # `step_count`) and wall clock (finished turns only), summed.
    step_count: int = 0
    duration_ms: int = 0
    turns: list[StudioRunOut]
    transcript: list[StudioTranscriptEntry]
    trimmed_run_ids: list[str]
    next_before_turn: int | None


class NodeOutputOut(BaseModel):
    """One node's persisted output: §17.1 items grouped by output port."""

    node_id: str
    output_ref: str | None
    ports: dict[str, list[dict[str, Any]]]
    # Step Workbench 1.4: what the step sent (HTTP request, final LLM message
    # list, email, message), or in a dry run would have sent. Redacted by the
    # engine before it was stored; `None` for a step that reports nothing.
    sent: dict[str, Any] | None = None


class RunDefinitionOut(BaseModel):
    """**The workflow this run actually executed**, whatever it was published as.

    Two things can be true of a run: it came from an immutable `flow_versions`
    row (`flow_version > 0`), or it was a draft test-run whose definition was
    snapshotted into the object store at launch and recorded as `runs.input_ref`
    (`flow_version = 0` — see this module's docstring). Both are frozen records
    of what ran; only the first had a route.

    That gap was visible in the product. `/runs/:id` draws its run map from the
    version that ran, so it withheld the map for every draft test-run — the
    commonest kind of run there is while a workflow is being built — and the
    page said why only in a widget at the bottom of the details fold. The reader
    saw a section quietly change shape with nothing accounting for it.

    `source` is part of the contract rather than an implementation note: a
    caller that falls back to the live draft (as the frontend did for every
    draft run) is showing a workflow that may have been edited since, and it can
    only say so honestly if the server tells it which of the three it got.
    """

    #: `version` — an immutable published version. `snapshot` — the draft as it
    #: stood when this run launched, read from `input_ref`. Both are exact.
    source: Literal["version", "snapshot"]
    #: The published version number, or 0 for a draft test-run's snapshot.
    flow_version: int
    definition: FlowDefinition


# P9.2/§WS2: a flow is callable as a sub-workflow (Run Sub-workflow's target,
# a Loop's body) only if it carries a Sub-workflow Trigger — the same test
# `stage_subflow_input`/`stage_loop_iteration` apply to the child before they
# start it. Computing it here is what lets the editor's picker offer only the
# flows that can actually run, instead of letting the author pick any pipeline
# and learn at run time. Node type names are code constants, never user input,
# so inlining them as literals carries no injection surface — and keeping them
# out of the bind params leaves every `_FLOW_SELECT` caller's params dict alone.
_SUBFLOW_TRIGGER_LITERALS = ", ".join(f"'{name}'" for name in sorted(SUBWORKFLOW_TRIGGER_TYPES))

# The *published* definition is what a parent actually loads and runs, so that
# is what the flag reports; an unpublished flow is judged by its draft instead,
# so a body still being built shows up in the picker as "publish first" rather
# than vanishing from it. `jsonb_typeof` guards a definition whose `nodes` is
# missing or malformed — `jsonb_array_elements` errors on a non-array.
_SUBFLOW_DEFINITION = "COALESCE(v.definition, f.draft_definition)"
_HAS_SUBWORKFLOW_TRIGGER = (
    " EXISTS (SELECT 1 FROM jsonb_array_elements("
    f"   CASE WHEN jsonb_typeof({_SUBFLOW_DEFINITION} -> 'nodes') = 'array'"
    f"        THEN {_SUBFLOW_DEFINITION} -> 'nodes' ELSE '[]'::jsonb END) AS node(value)"
    f"  WHERE node.value ->> 'type' IN ({_SUBFLOW_TRIGGER_LITERALS}))"
    " AS has_subworkflow_trigger,"
)

# Workflow-v3 phase 2 (T2.2): which flows this one runs as children, so `/flows`
# can nest a loop body under the flow that owns it instead of listing it as an
# indistinguishable sibling. Derived rather than stored for the same reason the
# flag above is: a `parent_flow_id` column would need a backfill plus a hook in
# every create/update/duplicate/rollback/import path, and would still drift on
# whichever path was missed. This cannot drift — it *is* the definition.
_CHILD_FLOW_NODE_LITERALS = ", ".join(
    f"'{name}'" for name in sorted(CREW_NODE_TYPES | SUBFLOW_NODE_TYPES | LOOP_NODE_TYPES)
)

# Deliberately **draft-first**, the opposite of `_HAS_SUBWORKFLOW_TRIGGER` above.
# The flag answers "what would run", so it reads the published definition; this
# answers "what is the author building", and the listing must nest a Loop added
# five minutes ago and not yet published. `NULLIF` treats the `'{}'` seed as
# "no draft yet" — the same reading `_flow_out` gives it — and falls back to the
# published definition so a code-managed flow with no studio draft still nests.
_SUBFLOW_PARENT_DEFINITION = "COALESCE(NULLIF(f.draft_definition, '{}'::jsonb), v.definition)"

# The child's id lives under `crew_flow_id` for a Crew step and `flow_id` for
# Loop and Sub-workflow; `COALESCE` takes whichever the node carries. `DISTINCT`
# because one parent may run the same child from several steps and the listing
# wants the set, not the multiset; `ORDER BY` so the array is stable across
# reads and a test can assert it literally.
_SUB_WORKFLOW_IDS = (
    " (SELECT COALESCE(jsonb_agg(DISTINCT child.id ORDER BY child.id), '[]'::jsonb)"
    "  FROM jsonb_array_elements("
    f"   CASE WHEN jsonb_typeof({_SUBFLOW_PARENT_DEFINITION} -> 'nodes') = 'array'"
    f"        THEN {_SUBFLOW_PARENT_DEFINITION} -> 'nodes' ELSE '[]'::jsonb END) AS node(value)"
    "  CROSS JOIN LATERAL (SELECT COALESCE(node.value -> 'params' ->> 'flow_id',"
    "    node.value -> 'params' ->> 'crew_flow_id') AS id) AS child"
    f"  WHERE node.value ->> 'type' IN ({_CHILD_FLOW_NODE_LITERALS})"
    "    AND child.id IS NOT NULL) AS sub_workflow_ids,"
)

#: R13: the draft's node count, computed where the definition is, so a list
#: need not ship the definition to count it.
_STEP_COUNT = (
    "(CASE WHEN jsonb_typeof(f.draft_definition->'nodes') = 'array'"
    " THEN jsonb_array_length(f.draft_definition->'nodes') ELSE 0 END)"
)

_FLOW_SELECT = (
    "SELECT f.id, f.name, f.flow_type, f.draft_definition, f.task_queue, f.is_active,"
    f" {_STEP_COUNT} AS step_count,"
    " f.created_at, f.updated_at, f.folder_id, f.description,"
    " COALESCE(v.version, 0) AS published_version,"
    " (SELECT lv.status FROM flow_versions lv WHERE lv.flow_id = f.id"
    "  ORDER BY lv.version DESC LIMIT 1) AS latest_status,"
    f"{_HAS_SUBWORKFLOW_TRIGGER}"
    f"{_SUB_WORKFLOW_IDS}"
    " origin.template_install_id, origin.template_package_name,"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_object('id', t.id, 'name', t.name)"
    "   ORDER BY t.name), '[]'::jsonb) FROM flow_tags ft JOIN tags t ON t.id = ft.tag_id"
    "  WHERE ft.flow_id = f.id) AS tags, f.managed_by,"
    " (SELECT d.id FROM flow_draft_revisions d WHERE d.flow_id = f.id"
    "  ORDER BY d.id DESC LIMIT 1) AS draft_revision_id"
    " FROM flows f LEFT JOIN flow_versions v ON v.id = f.active_version_id"
    " LEFT JOIN LATERAL ("
    "  SELECT ti.id AS template_install_id, ti.package_name AS template_package_name"
    "  FROM template_install_resources tir"
    "  JOIN template_installs ti ON ti.id = tir.install_id"
    "  WHERE tir.resource_id = f.id AND tir.kind = 'Flow'"
    "    AND tir.workspace_id = f.workspace_id"
    "  ORDER BY tir.created_at DESC LIMIT 1"
    ") origin ON true"
)


#: The list's select: the same columns minus the draft definition itself.
_FLOW_LIST_SELECT = _FLOW_SELECT.replace(" f.draft_definition,", "", 1)


def _publish_status(latest_status: str | None) -> Literal["idle", "pending_gate", "blocked"]:
    """Map the latest version's row status to the editor's publish banner."""
    if latest_status == "pending_gate":
        return "pending_gate"
    if latest_status == "blocked":
        return "blocked"
    return "idle"


def _flow_routing(definition: FlowDefinition) -> tuple[str, str]:
    """§6.11: crews route to tq-crew; pipelines to tq-default."""
    flow_type = definition.flow_type
    task_queue = TQ_CREW if flow_type == "crew" else TQ_DEFAULT
    return flow_type, task_queue


def _flow_out(row: Any) -> StudioFlowOut:
    draft = row.draft_definition or None
    return StudioFlowOut(
        **_flow_summary(row).model_dump(),
        definition=draft if draft else None,  # '{}' seed reads as "no draft yet"
    )


def _flow_summary(row: Any) -> StudioFlowSummary:
    return StudioFlowSummary(
        id=str(row.id),
        name=row.name,
        flow_type=row.flow_type,
        step_count=int(row.step_count or 0),
        published_version=row.published_version,
        is_active=row.is_active,
        publish_status=_publish_status(getattr(row, "latest_status", None)),
        has_subworkflow_trigger=bool(row.has_subworkflow_trigger),
        sub_workflow_ids=[str(child) for child in (row.sub_workflow_ids or [])],
        template_install_id=(
            str(row.template_install_id)
            if getattr(row, "template_install_id", None) is not None
            else None
        ),
        template_package_name=getattr(row, "template_package_name", None),
        folder_id=str(row.folder_id) if row.folder_id is not None else None,
        description=row.description,
        tags=[FlowTagOut(id=str(t["id"]), name=t["name"]) for t in row.tags],
        managed_by=row.managed_by,
        draft_revision_id=str(row.draft_revision_id) if row.draft_revision_id else None,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _fetch_flow(conn: AsyncConnection, workspace_id: str, flow_id: str) -> Any:
    row = (
        await conn.execute(
            text(f"{_FLOW_SELECT} WHERE f.id = :id AND f.workspace_id = :ws"),
            {"id": flow_id, "ws": workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} not found")
    return row


_STUDIO_RUN_SELECT = (
    "SELECT r.id, r.flow_id, r.flow_version, r.status, r.error, r.trigger_type,"
    " r.created_at, r.started_at, r.completed_at, r.tokens_in, r.tokens_out,"
    " r.total_cost_usd, r.trust_status, r.output_ref, f.name AS flow_name,"
    " r.metadata, r.replay_of_run_id, r.replay_scope, r.replay_step,"
    " r.conversation_id,"
    # A1: the run's place among all its conversation's runs, a range count on
    # `runs_workspace_conversation_idx`. The CASE keeps pipeline runs from
    # paying for it: a branch's subquery runs only when that branch is taken.
    " CASE WHEN r.conversation_id IS NULL THEN NULL ELSE"
    " (SELECT count(*) FROM runs t WHERE t.workspace_id = r.workspace_id"
    " AND t.conversation_id = r.conversation_id AND t.id <= r.id) END AS turn,"
    " COALESCE(r.end_user_id,"
    " (SELECT c.end_user_id FROM conversations c WHERE c.id = r.conversation_id))"
    " AS end_user_id,"
    # C4 (decision 3): a crew run's steps are its step tree's rows, stored on
    # the run when it ends; any other run's are its `run_steps` rows.
    " COALESCE(r.crew_step_count, sc.step_count) AS step_count,"
    " sc.pinned_steps, sc.metered_steps, sc.unpriced_steps"
    " FROM runs r JOIN flows f ON f.id = r.flow_id"
    # One pass over the run's steps for every count the list needs. The three
    # cost counts are what let a zero total say *why* it is zero — pinned,
    # nothing metered, or genuinely free — instead of always printing `free`.
    " CROSS JOIN LATERAL (SELECT count(*) AS step_count,"
    " count(*) FILTER (WHERE s.origin = 'pinned') AS pinned_steps,"
    " count(*) FILTER (WHERE s.cost_source IS NOT NULL) AS metered_steps,"
    " count(*) FILTER (WHERE s.cost_source = 'unpriced') AS unpriced_steps"
    " FROM run_steps s WHERE s.run_id = r.id) sc"
)


def _studio_run_out(row: Any) -> StudioRunOut:
    return StudioRunOut(
        # `_run_out` fills the usage rollup, `trigger_type`, `output_ref` (A1),
        # the step cost counts, metadata and end user (batch B); only studio
        # chrome is added here.
        **_run_out(row).model_dump(),
        flow_name=row.flow_name,
        step_count=row.step_count,
        trust_status=str(row.trust_status),
        trace_id=run_trace_id_hex(str(row.id)),
        replay_of_run_id=(
            str(row.replay_of_run_id) if getattr(row, "replay_of_run_id", None) else None
        ),
        replay_scope=getattr(row, "replay_scope", None),
        replay_step=getattr(row, "replay_step", None),
        conversation_id=str(row.conversation_id) if row.conversation_id else None,
        turn=row.turn,
    )


async def _fetch_run(conn: AsyncConnection, workspace_id: str, run_id: str) -> Any:
    row = (
        await conn.execute(
            text(f"{_STUDIO_RUN_SELECT} WHERE r.id = :id AND r.workspace_id = :ws"),
            {"id": run_id, "ws": workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"run {run_id} not found")
    return row


# -- flows (draft persistence) ------------------------------------------------


async def _require_folder_target(
    conn: AsyncConnection, authz: Authz, permission: str, folder_id: str
) -> None:
    """A folder named in a body (R8): 422 when it does not exist, then the
    permission on its project."""
    try:
        uuid.UUID(folder_id)
    except ValueError:
        raise ApiError(422, "validation_error", f"folder {folder_id} not found") from None
    exists = (
        await conn.execute(text("SELECT 1 FROM folders WHERE id = :id"), {"id": folder_id})
    ).first()
    if exists is None:
        raise ApiError(422, "validation_error", f"folder {folder_id} not found")
    require_on(authz, permission, await resolve_ref(conn, "folder", folder_id))


@studio_flows_router.post("/flows", status_code=201)
async def create_flow(
    body: StudioFlowCreate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> StudioFlowOut:
    if body.folder_id is None and not authz.wide("draft:flows"):
        raise ApiError(422, "validation_error", "Choose a folder for the new workflow")
    await validate_definition_for_workspace(
        body.definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
    )
    flow_type, task_queue = _flow_routing(body.definition)
    flow_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        if body.folder_id is not None:
            await _require_folder_target(conn, authz, "draft:flows", body.folder_id)
        await _check_skill_attachments(conn, body.definition, deps.registry)
        try:
            await conn.execute(
                text(
                    "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                    " draft_definition, description, folder_id)"
                    " VALUES (:id, :ws, :name, :flow_type, :task_queue,"
                    " CAST(:definition AS jsonb), :description, :folder_id)"
                ),
                {
                    "folder_id": body.folder_id,
                    "id": flow_id,
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "flow_type": flow_type,
                    "task_queue": task_queue,
                    "definition": json.dumps(
                        body.definition.model_dump(mode="json", by_alias=True)
                    ),
                    "description": body.description,
                },
            )
        except IntegrityError as error:
            raise ApiError(
                409,
                "conflict",
                f"a workflow named {body.name!r} already exists in this workspace",
            ) from error
        # CN6/T3.1: package sets are ensured after the definition is written, so
        # a save that fails validation never leaves a set behind.
        await sync_code_packages(conn, ctx, body.definition, deps=deps)
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    return _flow_out(row)


@studio_flows_router.get("/flows")
async def list_flows(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    folder_id: str | None = None,
    project_id: str | None = None,
    tag_id: str | None = None,
    limit: Annotated[int | None, Query(ge=1, le=500)] = None,
    cursor: str | None = None,
) -> StudioFlowPage:
    """Optionally filtered by organization (P9.3): a folder, a project (any
    folder in it), or a tag. Newest-edited first.

    R13: rows are summaries (no draft definition; `GET /flows/{id}` has it).
    Without `limit` every flow comes back, as the pickers and the `/flows`
    hierarchy need the whole catalog. With it, a keyset page over
    `(updated_at, id)`; `next_cursor` continues it."""
    scope, params = folder_filter(authz, "read:workspace", "f.folder_id")
    where = f" WHERE f.workspace_id = :ws AND {scope}"
    params["ws"] = ctx.workspace_id
    if folder_id is not None:
        where += " AND f.folder_id = :folder_id"
        params["folder_id"] = folder_id
    if project_id is not None:
        where += " AND f.folder_id IN (SELECT id FROM folders WHERE project_id = :project_id)"
        params["project_id"] = project_id
    if tag_id is not None:
        where += " AND EXISTS (SELECT 1 FROM flow_tags ft WHERE ft.flow_id = f.id"
        where += " AND ft.tag_id = :tag_id)"
        params["tag_id"] = tag_id
    if cursor is not None:
        params["cur_at"], params["cur_id"] = decode_cursor(cursor)
        where += " AND (f.updated_at, f.id) < (:cur_at, CAST(:cur_id AS uuid))"
    order = " ORDER BY f.updated_at DESC, f.id DESC"
    if limit is not None:
        order += " LIMIT :limit"
        params["limit"] = limit + 1  # one extra row says whether there is more
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (await conn.execute(text(f"{_FLOW_LIST_SELECT}{where}{order}"), params)).all()
    next_cursor = None
    if limit is not None and len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(rows[-1].updated_at, str(rows[-1].id))
    return StudioFlowPage(items=[_flow_summary(row) for row in rows], next_cursor=next_cursor)


# -- rollup (listing conformance) --------------------------------------------
#
# Simpler than the agents rollup: `runs.flow_id` is a direct FK column, so
# attribution is a plain `GROUP BY flow_id` — no LATERAL scan through a flow
# definition's JSON nodes, because that machinery exists only to dig agent
# references out of a *different* flow's definition, not to find a run's own
# flow.
#
# R13: run counts, failures, last run, per-flow spend and the sparkline read
# `flow_run_days` (migration 1795500000), a trigger-kept rollup per flow
# version and UTC day, instead of grouping raw `runs`/`usage_ledger` rows on
# every load. Windows are therefore whole UTC days, today included, as the
# sparkline's always were. Two figures stay on the raw tables: the median run
# time (a median does not roll up) and the headline spend, which for a
# workspace-wide reader includes spend no run owns (knowledge ingestion).

#: The first UTC day of a `:days`-day window that ends today.
_WINDOW_START = "((now() AT TIME ZONE 'UTC')::date - (:days - 1))"
_PREV_START = "((now() AT TIME ZONE 'UTC')::date - (:days2 - 1))"

_ROLLUP_FLOWS_TOTALS = (
    "SELECT count(*) AS flows_total,"
    " count(*) filter (where created_at >= date_trunc('month', now())) AS added_this_month"
    " FROM flows f WHERE f.workspace_id = :ws AND {flow_scope}"
)

_ROLLUP_FLOW_RUN_COUNTS = (
    "SELECT"
    f" COALESCE(sum(d.runs) filter (where d.day >= {_WINDOW_START}), 0) AS runs,"
    f" COALESCE(sum(d.runs) filter (where d.day < {_WINDOW_START}), 0) AS runs_prev"
    " FROM flow_run_days d"
    f" WHERE d.workspace_id = :ws AND d.day >= {_PREV_START} AND {{day_scope}}"
)

# R2-F-009/R3-F-006: `avg_ms` used to be a plain mean over *every* terminal
# run in the window — failed, cancelled, and any run that sat parked in a
# Wait step or on human-in-the-loop approval, whose wall-clock duration has
# nothing to do with how long the workflow's own steps took. One HiL run left
# open over lunch could single-handedly produce a 40-minute "average". Median
# of succeeded runs only: a small number of pathological outliers can't drag
# the figure, and a run that never finished can't count at all.
_ROLLUP_FLOW_MEDIAN_RUN = (
    "SELECT"
    " percentile_cont(0.5) within group ("
    "   order by extract(epoch from (completed_at - started_at)) * 1000"
    " ) filter (where status = 'succeeded' and completed_at is not null"
    "     and started_at is not null) AS avg_ms"
    " FROM runs"
    " WHERE workspace_id = :ws"
    f" AND created_at >= ({_WINDOW_START}::timestamp AT TIME ZONE 'UTC')"
    " AND {run_scope}"
)

# `:days2` (`2 * days`, bound by the caller) both drives `spend_prev` and
# bounds the outer `WHERE` so the planner can prune.
_ROLLUP_FLOW_SPEND_WINDOW_TOTALS = (
    "SELECT"
    " COALESCE(SUM(cost_usd) filter (where created_at >= now() - make_interval(days => :days)), 0)"
    "   AS spend_usd,"
    " COALESCE(SUM(cost_usd) filter (where created_at >= now() - make_interval(days => :days2)"
    "   and created_at < now() - make_interval(days => :days)), 0) AS spend_prev"
    " FROM usage_ledger"
    " WHERE workspace_id = :ws AND created_at >= now() - make_interval(days => :days2)"
    " AND {spend_scope}"
)

# One row per flow (LEFT JOIN from the full `flows` set) — a flow with no
# runs in the window still gets a row of zeros/nulls, never gets dropped.
_ROLLUP_FLOW_RUN_TOTALS = (
    "SELECT f.id AS flow_id, COALESCE(sum(d.runs), 0) AS runs, max(d.last_run_at) AS last_run_at,"
    " COALESCE(sum(d.failed_runs), 0) AS failed_runs, COALESCE(sum(d.spend_usd), 0) AS spend_usd"
    " FROM flows f"
    " LEFT JOIN flow_run_days d ON d.workspace_id = f.workspace_id AND d.flow_id = f.id"
    f"   AND d.day >= {_WINDOW_START}"
    " WHERE f.workspace_id = :ws AND {flow_scope}"
    " GROUP BY f.id"
    " ORDER BY f.id"
)

# Every flow x every day in the window, zero-filled — a shorter array would
# silently shift the client's sparkline.
_ROLLUP_FLOW_RUNS_BY_DAY = (
    "WITH day_series AS ("
    f"  SELECT generate_series({_WINDOW_START}, (now() AT TIME ZONE 'UTC')::date,"
    "    interval '1 day')::date AS day"
    "), run_days AS ("
    "  SELECT flow_id, day, sum(runs) AS runs FROM flow_run_days"
    f"  WHERE workspace_id = :ws AND day >= {_WINDOW_START}"
    "  GROUP BY flow_id, day"
    ")"
    " SELECT f.id AS flow_id, d.day, COALESCE(rd.runs, 0) AS runs"
    " FROM flows f"
    " CROSS JOIN day_series d"
    " LEFT JOIN run_days rd ON rd.flow_id = f.id AND rd.day = d.day"
    " WHERE f.workspace_id = :ws AND {flow_scope}"
    " ORDER BY f.id, d.day"
)


# Registered ahead of `/{flow_id}` below — Starlette matches routes in
# registration order, and `/{flow_id}` would otherwise swallow `/rollup` as
# flow_id="rollup" (same trap `agents_api.py` documents).
@studio_flows_router.get("/flows/rollup")
async def get_flows_rollup(
    ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep, days: int = Query(7, ge=1, le=90)
) -> FlowRollup:
    """A9: sums over the flows the caller can see. For a workspace-wide holder
    that is the whole workspace, spend not attributed to a run included; for a
    project member it is their projects' flows, their runs and those runs'
    spend only."""
    flow_scope, scope_params = flow_filter(authz, "read:workspace", "f.id")
    run_scope, _ = flow_filter(authz, "read:workspace", "flow_id")
    day_scope, _ = flow_filter(authz, "read:workspace", "d.flow_id")
    if run_scope == "TRUE":
        spend_scope = "TRUE"
    else:
        inner, _ = flow_filter(authz, "read:workspace", "authz_r.flow_id")
        spend_scope = f"run_id IN (SELECT authz_r.id FROM runs authz_r WHERE {inner})"
    scopes = {
        "flow_scope": flow_scope,
        "run_scope": run_scope,
        "day_scope": day_scope,
        "spend_scope": spend_scope,
    }

    def sql(template: str) -> Any:
        return text(template.format(**scopes))

    params = {"ws": ctx.workspace_id, "days": days, "days2": days * 2, **scope_params}
    async with _tx(deps, ctx.workspace_id) as conn:
        flows_totals = (await conn.execute(sql(_ROLLUP_FLOWS_TOTALS), params)).one()
        run_counts = (await conn.execute(sql(_ROLLUP_FLOW_RUN_COUNTS), params)).one()
        median = (await conn.execute(sql(_ROLLUP_FLOW_MEDIAN_RUN), params)).one()
        spend_window = (await conn.execute(sql(_ROLLUP_FLOW_SPEND_WINDOW_TOTALS), params)).one()
        run_totals = (await conn.execute(sql(_ROLLUP_FLOW_RUN_TOTALS), params)).all()
        day_rows = (await conn.execute(sql(_ROLLUP_FLOW_RUNS_BY_DAY), params)).all()

    runs_by_day: dict[str, list[int]] = {}
    for row in day_rows:
        runs_by_day.setdefault(str(row.flow_id), []).append(int(row.runs))

    return FlowRollup(
        window_days=days,
        totals=FlowRollupTotals(
            flows_total=int(flows_totals.flows_total),
            added_this_month=int(flows_totals.added_this_month),
            runs=int(run_counts.runs),
            runs_prev=int(run_counts.runs_prev),
            avg_run_ms=None if median.avg_ms is None else float(median.avg_ms),
            spend_usd=float(spend_window.spend_usd),
            spend_prev=float(spend_window.spend_prev),
        ),
        items=[
            FlowRollupEntry(
                flow_id=str(row.flow_id),
                runs=int(row.runs),
                runs_by_day=runs_by_day.get(str(row.flow_id), [0] * days),
                last_run_at=row.last_run_at,
                spend_usd=float(row.spend_usd),
                failed_runs=int(row.failed_runs),
            )
            for row in run_totals
        ],
    )


@studio_flows_router.get("/flows/{flow_id}")
async def get_flow(
    flow_id: str, ctx: WorkspaceDep, deps: DepsDep, edit_session: EditSessionDep = None
) -> StudioFlowOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        lock = await read_edit_lock(conn, flow_id)
    held = (
        lock is not None
        and edit_session is not None
        and lock.session_id == edit_session
        and lock.user_id == _session_user_id(ctx)
    )
    return _flow_out(row).model_copy(update={"edit_lock": _edit_lock_out(lock, held=held)})


class FlowOrganizationPut(BaseModel):
    """Full-set semantics (P9.3): `folder_id: null` unfiles the flow and
    `tag_ids` replaces the tag set — no tri-state merge."""

    folder_id: str | None = None
    tag_ids: list[str] = []


@studio_flows_router.put("/flows/{flow_id}/organization")
async def set_flow_organization(
    flow_id: str, body: FlowOrganizationPut, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> StudioFlowOut:
    """The route gate covers the source (the flow's current project); this
    covers the destination (R8). Unfiling needs `write:flows` workspace-wide:
    an unfiled flow has no project, so a project member would lose it."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        if body.folder_id is not None:
            # RLS: a foreign workspace's folder reads as absent (422).
            await _require_folder_target(conn, authz, "write:flows", body.folder_id)
        elif not authz.wide("write:flows"):
            raise ApiError(
                403, "forbidden", "Moving a workflow out of every project needs workspace access"
            )
        tag_ids = list(dict.fromkeys(body.tag_ids))  # de-dupe, keep order
        if tag_ids:
            known = {
                str(row.id)
                for row in await conn.execute(
                    text("SELECT id FROM tags WHERE id = ANY(CAST(:ids AS uuid[]))"),
                    {"ids": tag_ids},
                )
            }
            missing = [tag for tag in tag_ids if tag not in known]
            if missing:
                raise ApiError(422, "validation_error", "unknown tags", detail={"missing": missing})
        await conn.execute(
            text("UPDATE flows SET folder_id = :folder_id, updated_at = now() WHERE id = :id"),
            {"folder_id": body.folder_id, "id": flow_id},
        )
        await conn.execute(text("DELETE FROM flow_tags WHERE flow_id = :id"), {"id": flow_id})
        for tag_id in tag_ids:
            await conn.execute(
                text(
                    "INSERT INTO flow_tags (workspace_id, flow_id, tag_id)"
                    " VALUES (:ws, :flow_id, :tag_id)"
                ),
                {"ws": ctx.workspace_id, "flow_id": flow_id, "tag_id": tag_id},
            )
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    return _flow_out(row)


@studio_flows_router.put("/flows/{flow_id}")
async def update_flow(
    flow_id: str,
    body: StudioFlowUpdate,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    if body.definition is not None:
        await validate_definition_for_workspace(
            body.definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        if body.definition is not None:
            # C2a: one editor at a time — a tab that doesn't hold the lock is refused.
            await check_edit_lock(conn, flow_id, edit_session, _session_user_id(ctx))
            # C3: and a save from a stale draft is refused, whoever wrote since.
            if "base_revision_id" in body.model_fields_set:
                await check_draft_base(conn, flow_id, body.base_revision_id)
            await _guard_draft_write(conn, current, body.definition, body.override_managed, deps)
        if body.name is not None:
            try:
                await conn.execute(
                    text("UPDATE flows SET name = :name, updated_at = now() WHERE id = :id"),
                    {"name": body.name, "id": flow_id},
                )
            except IntegrityError as error:
                raise ApiError(
                    409,
                    "conflict",
                    f"a workflow named {body.name!r} already exists in this workspace",
                ) from error
        if body.description is not None:
            await conn.execute(
                text(
                    "UPDATE flows SET description = :description, updated_at = now() WHERE id = :id"
                ),
                {"description": body.description, "id": flow_id},
            )
        if body.definition is not None:
            await check_flow_references(conn, authz, body.definition)
            await _write_draft(conn, ctx, deps, flow_id, body.definition, source="editor")
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    return _flow_out(row)


async def _guard_draft_write(
    conn: AsyncConnection,
    current: Any,
    definition: FlowDefinition,
    override_managed: bool,
    deps: V1Deps,
) -> None:
    """The checks a hand edit of the draft passes on its transaction (save and
    the Draft history restores alike); `validate_definition_for_workspace`
    runs before the transaction opens."""
    # B4: a code-managed flow's source of truth is the repo. A hand-edit needs an
    # explicit override (the studio confirms first); without it, refuse rather
    # than silently clobber what the next `tamtree push` would overwrite.
    if current.managed_by == "code" and not override_managed:
        raise ApiError(
            409,
            "managed_by_code",
            "This flow is managed by code — the repository is its source of truth. "
            "Edit it in code and `tamtree push`, or override to hand-edit "
            "(your change will be overwritten by the next push).",
        )
    await _check_skill_attachments(conn, definition, deps.registry)


async def _write_draft(
    conn: AsyncConnection,
    ctx: WorkspaceContext,
    deps: V1Deps,
    flow_id: str,
    definition: FlowDefinition,
    *,
    source: DraftSource,
    restored_from: str | None = None,
) -> None:
    """Replace the draft, recording the revision first (draft history)."""
    dumped = definition.model_dump(mode="json", by_alias=True)
    flow_type, task_queue = _flow_routing(definition)
    await record_draft_revision(
        conn,
        workspace_id=ctx.workspace_id,
        flow_id=flow_id,
        definition=dumped,
        source=source,
        author_id=_session_user_id(ctx),
        restored_from=restored_from,
    )
    await conn.execute(
        text(
            "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
            " flow_type = :flow_type, task_queue = :task_queue,"
            " updated_at = now() WHERE id = :id"
        ),
        {
            "definition": json.dumps(dumped),
            "flow_type": flow_type,
            "task_queue": task_queue,
            "id": flow_id,
        },
    )
    await sync_code_packages(conn, ctx, definition, deps=deps)


@studio_flows_router.delete("/flows/{flow_id}", status_code=204)
async def delete_flow(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        published = await _fetch_published_definition(conn, ctx.workspace_id, flow_id)
        digest_names = digest_names_in(published.nodes) if published is not None else []
        waiting = await waiting_digest_keys(conn, digest_names)
        # The FK cascade removes trigger rows but not Temporal Schedules —
        # deregister first (P3.3 accept: deleting the flow removes them).
        await deregister_flow_triggers(
            conn, workspace_id=ctx.workspace_id, flow_id=flow_id, temporal=deps.temporal
        )
        # Digest: the flow's digests go with it, waiting items included —
        # unlike a deactivation, there is no later activation to release them.
        await delete_digest_items(conn, digest_names)
        await conn.execute(text("DELETE FROM flows WHERE id = :id"), {"id": flow_id})
    await cancel_digest_workflows(deps.temporal, ctx.workspace_id, waiting)
    return Response(status_code=204)


def _duplicate_name(original: str, taken: set[str]) -> str:
    """`"<name> (copy)"`, then `"<name> (copy 2)"`, `"(copy 3)"`… until free.
    Names are unique per workspace; a predictable free name keeps duplicate
    from 409ing and the listing readable after repeated copies."""
    candidate = f"{original} (copy)"
    if candidate not in taken:
        return candidate
    n = 2
    while f"{original} (copy {n})" in taken:
        n += 1
    return f"{original} (copy {n})"


@studio_flows_router.post("/flows/{flow_id}/duplicate", status_code=201)
async def duplicate_flow(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioFlowOut:
    """Clone a flow's **draft** into a brand-new draft flow (G2). The copy is
    independent: a fresh id, `"<name> (copy)"`, the source's `draft_definition`
    verbatim (invariant: the stored format is copied, never transformed), and
    nothing else — `active_version_id` stays NULL, no `flow_versions` rows are
    copied, and no triggers are registered (only publish/activate register
    triggers, §6.2). Editor authz + workspace-scoped 404 come from the §11.1
    matrix, same as flow update."""
    new_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        # A targeted existence/name read — the copy only needs the source name,
        # so avoid the full `_FLOW_SELECT` (draft JSONB + correlated subqueries).
        # The explicit 404 mirrors `_fetch_flow`: without it a missing/foreign
        # source would insert 0 rows and surface as a confusing later error.
        source = (
            await conn.execute(
                text("SELECT name FROM flows WHERE id = :src AND workspace_id = :ws"),
                {"src": flow_id, "ws": ctx.workspace_id},
            )
        ).first()
        if source is None:
            raise ApiError(404, "not_found", f"flow {flow_id} not found")
        taken = {
            row.name
            for row in await conn.execute(
                text("SELECT name FROM flows WHERE workspace_id = :ws"),
                {"ws": ctx.workspace_id},
            )
        }
        new_name = _duplicate_name(source.name, taken)
        # INSERT … SELECT copies draft_definition/flow_type/task_queue/folder_id
        # straight from the source row: the draft is duplicated byte-for-byte and
        # never revalidated or reshaped, and the copy lands in the same folder as
        # its source. active_version_id / is_active keep their column defaults
        # (NULL / false) — the copy is a pristine draft.
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " folder_id, draft_definition, description)"
                " SELECT :new_id, workspace_id, :name, flow_type, task_queue,"
                " folder_id, draft_definition, description"
                " FROM flows WHERE id = :src AND workspace_id = :ws"
            ),
            {"new_id": new_id, "name": new_name, "src": flow_id, "ws": ctx.workspace_id},
        )
        await record_audit(
            conn,
            ctx,
            action="flow.duplicate",
            target_type="flow",
            target_id=new_id,
            metadata={"source_flow_id": flow_id},
        )
        row = await _fetch_flow(conn, ctx.workspace_id, new_id)
    return _flow_out(row)


# -- publish + activation lifecycle (P3.1, WS1) --------------------------------


def _session_user_id(ctx: WorkspaceContext) -> str | None:
    """`flow_versions.published_by` from the session principal (`user:{id}`)."""
    principal = ctx.principal
    return principal.removeprefix("user:") if principal.startswith("user:") else None


async def _fetch_published_definition(
    conn: AsyncConnection, workspace_id: str, flow_id: str
) -> FlowDefinition | None:
    row = (
        await conn.execute(
            text(
                "SELECT v.definition FROM flows f"
                " JOIN flow_versions v ON v.id = f.active_version_id"
                " WHERE f.id = :id AND f.workspace_id = :ws"
            ),
            {"id": flow_id, "ws": workspace_id},
        )
    ).first()
    return FlowDefinition.model_validate(row.definition) if row is not None else None


@studio_flows_router.post("/flows/{flow_id}/publish")
async def publish_flow(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    body: Annotated[FlowPublishIn | None, Body()] = None,
) -> StudioFlowOut:
    """Copy the draft into an immutable `flow_versions` row (§WS1). Promotion
    gate (P7.5): with no gate-attached suites the version activates inline
    (moves `active_version_id`, re-registers an active flow's triggers). With
    gates, the candidate lands **un-activated** (`pending_gate`) and the
    tamtree-system `PromotionWorkflow` runs one `EvalRunWorkflow` per suite in
    simulate mode — it activates the version only when every suite scores
    `>= threshold`, else leaves it `blocked`. Poll `GET …/publish-status`.
    The staging core is shared with rollback and `/v1` (P9.1,
    `publishing.py`)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        staged = await stage_publish(
            conn,
            ctx=ctx,
            db=deps.db,
            registry=deps.registry,
            temporal=deps.temporal,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            published_by=_session_user_id(ctx),
            note=body.note if body else None,
            authz=authz,
        )
        # SEC-H1 minimum event set: publish is auditable.
        await record_audit(
            conn,
            ctx,
            action="flow.publish",
            target_type="flow",
            target_id=flow_id,
            metadata={"version": staged.version, "gated": staged.status == "pending_gate"},
        )
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    await dispatch_promotion(deps.temporal_system, staged)
    return _flow_out(row)


@studio_flows_router.post("/flows/{flow_id}/activate")
async def activate_flow(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioFlowOut:
    """Turn the published version's triggers on. Draft-only flows cannot
    activate — publish first (§6.2: triggers always execute the published
    version). Idempotent: re-activating re-converges the registrations."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        definition = await _fetch_published_definition(conn, ctx.workspace_id, flow_id)
        if definition is None:
            raise ApiError(
                409, "conflict", f"flow {flow_id} has no published version; publish it first"
            )
        await conn.execute(
            text("UPDATE flows SET is_active = true, updated_at = now() WHERE id = :id"),
            {"id": flow_id},
        )
        await register_flow_triggers(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            definition=definition,
            temporal=deps.temporal,
        )
        waiting = await waiting_digest_keys(conn, digest_names_in(definition.nodes))
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    # D7: items that waited while the flow was off are released by the usual
    # rule from now. After the commit, so the workflows find the digest active.
    await resume_digest_workflows(deps.temporal, ctx.workspace_id, waiting)
    return _flow_out(row)


@studio_flows_router.post("/flows/{flow_id}/deactivate")
async def deactivate_flow(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioFlowOut:
    """Turn triggers off and drop their registrations. Idempotent.

    Digest (D7): a digest's waiting items are kept, and released on the next
    activation; only the workflows waiting on them stop."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        digest_names = await _registered_digest_names(conn, flow_id)
        await conn.execute(
            text("UPDATE flows SET is_active = false, updated_at = now() WHERE id = :id"),
            {"id": flow_id},
        )
        await deregister_flow_triggers(
            conn, workspace_id=ctx.workspace_id, flow_id=flow_id, temporal=deps.temporal
        )
        waiting = await waiting_digest_keys(conn, digest_names)
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    await cancel_digest_workflows(deps.temporal, ctx.workspace_id, waiting)
    return _flow_out(row)


async def _registered_digest_names(conn: AsyncConnection, flow_id: str) -> list[str]:
    rows = (
        await conn.execute(
            text(
                "SELECT config->>'digest_name' AS name FROM triggers"
                " WHERE flow_id = :fid AND type = 'digest'"
            ),
            {"fid": flow_id},
        )
    ).all()
    return [str(row.name) for row in rows if row.name]


# -- promotion gates (P7.5) ---------------------------------------------------


def _gate_passed(run_status: str, score: float | None, threshold: float) -> bool | None:
    """A gate's verdict from its eval run: None while the run is still queued
    or running; True/False once it reaches a terminal state (fail-closed)."""
    if run_status not in ("succeeded", "failed"):
        return None
    return run_status == "succeeded" and score is not None and score >= threshold


@studio_flows_router.get("/flows/{flow_id}/publish-status")
async def get_publish_status(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> PublishStatusOut:
    """The latest version's promotion state plus the per-suite gate breakdown
    (P7.5). The editor polls this after publish while `status` is
    `pending_gate` and renders the result once it settles."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        version = (
            await conn.execute(
                text(
                    "SELECT version, status, eval_score FROM flow_versions"
                    " WHERE flow_id = :fid ORDER BY version DESC LIMIT 1"
                ),
                {"fid": flow_id},
            )
        ).first()
        if version is None:
            return PublishStatusOut(version=0, status="none", eval_score=None, gates=[])
        gate_rows = (
            await conn.execute(
                text(
                    "SELECT er.suite_id, s.name AS suite_name, er.status AS run_status,"
                    " er.score, COALESCE(g.threshold, 0.9) AS threshold"
                    " FROM eval_runs er JOIN eval_suites s ON s.id = er.suite_id"
                    " LEFT JOIN promotion_gates g"
                    "   ON g.suite_id = er.suite_id AND g.flow_id = er.flow_id"
                    " WHERE er.flow_id = :fid AND er.flow_version = :ver"
                    " ORDER BY s.name"
                ),
                {"fid": flow_id, "ver": version.version},
            )
        ).all()
    gates = [
        GateResultOut(
            suite_id=str(row.suite_id),
            suite_name=row.suite_name,
            threshold=float(row.threshold),
            score=float(row.score) if row.score is not None else None,
            run_status=row.run_status,
            passed=_gate_passed(
                row.run_status,
                float(row.score) if row.score is not None else None,
                float(row.threshold),
            ),
        )
        for row in gate_rows
    ]
    return PublishStatusOut(
        version=int(version.version),
        status=version.status,
        eval_score=float(version.eval_score) if version.eval_score is not None else None,
        gates=gates,
    )


@studio_flows_router.get("/flows/{flow_id}/triggers")
async def list_trigger_health(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> TriggerHealthPage:
    """P12.2 TR10e: this flow's registered triggers and their health — the
    editor's status dots and "Trigger activity" panel poll it.

    Only *registered* triggers appear: a trigger node exists in the definition
    from the moment it is drawn, but has no health until activation registers
    it, and that difference is exactly what the editor needs to show.

    Workspace-scoped by RLS like every studio read (I1). `next_fire_at` is
    asked of Temporal per schedule and suppressed on failure — a Temporal
    outage degrades the answer to nulls, it never 500s the editor (I8).
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT t.id, t.type, t.enabled, t.config, t.temporal_schedule_id,"
                    " ts.last_fire_at, ts.last_status, ts.last_error, ts.fired_count,"
                    " ts.filtered_count, ts.last_sample"
                    " FROM triggers t LEFT JOIN trigger_state ts ON ts.trigger_id = t.id"
                    " WHERE t.flow_id = :fid ORDER BY t.type, t.id"
                ),
                {"fid": flow_id},
            )
        ).all()
    # One Temporal round-trip per schedule, in parallel: the editor polls this
    # every 30 s, and K serial describes would stack K network RTTs onto it.
    next_fires = await asyncio.gather(
        *(_next_fire_at(deps, row.temporal_schedule_id) for row in rows)
    )
    items = []
    for row, next_fire_at in zip(rows, next_fires, strict=True):
        config = row.config or {}
        node_id = config.get("node_id")
        items.append(
            TriggerHealthOut(
                trigger_id=str(row.id),
                kind=str(row.type),
                node_id=str(node_id) if node_id else None,
                enabled=bool(row.enabled),
                last_fire_at=row.last_fire_at,
                last_status=row.last_status,
                last_error=row.last_error,
                fired_count=int(row.fired_count or 0),
                filtered_count=int(row.filtered_count or 0),
                next_fire_at=next_fire_at,
                last_sample=row.last_sample,
            )
        )
    return TriggerHealthPage(items=items)


@studio_flows_router.get("/triggers/attention")
async def list_trigger_attention(
    ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> TriggerAttentionPage:
    """Workspace-wide "needs attention": every *enabled* trigger whose last fire
    errored, across all flows (RLS-scoped, I1) — powers the Runs page banner so
    an owner discovers a workflow has stopped triggering without opening each
    editor. A failing trigger creates no run, so it is invisible in the run list
    itself; this is the same sanitized `trigger_state` health, lifted to the
    workspace. `last_error` is already scrubbed of URLs/secrets (LL6) and is
    shown verbatim. Newest failure first; no Temporal round-trip (unlike the
    per-flow health) — a banner never needs `next_fire_at`."""
    scope, params = folder_filter(authz, "read:runs", "f.folder_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT t.id, t.type, t.flow_id, f.name AS flow_name, t.config,"
                    " ts.last_fire_at, ts.last_status, ts.last_error"
                    " FROM triggers t JOIN flows f ON f.id = t.flow_id"
                    " JOIN trigger_state ts ON ts.trigger_id = t.id"
                    f" WHERE t.enabled AND ts.last_status = 'error' AND {scope}"
                    " ORDER BY ts.last_fire_at DESC NULLS LAST"
                ),
                params,
            )
        ).all()
    items = []
    for row in rows:
        node_id = (row.config or {}).get("node_id")
        items.append(
            TriggerAttentionOut(
                trigger_id=str(row.id),
                flow_id=str(row.flow_id),
                flow_name=str(row.flow_name),
                kind=str(row.type),
                node_id=str(node_id) if node_id else None,
                last_fire_at=row.last_fire_at,
                last_status=row.last_status,
                last_error=row.last_error,
            )
        )
    return TriggerAttentionPage(items=items)


class DigestKeyOut(BaseModel):
    """One key waiting in a digest. `key` is shown as given (R3: it can be
    personal data, and it is deleted with the rows); `key_hash` is what
    *Release now* names."""

    key: str
    key_hash: str
    count: int
    first_at: datetime
    last_at: datetime
    release_at: datetime


class DigestWaitingOut(BaseModel):
    """A Digest Trigger's panel (A11): what is waiting and when it goes."""

    trigger_id: str
    digest_name: str
    waiting_items: int
    keys: list[DigestKeyOut] = []


class DigestReleaseIn(BaseModel):
    """*Release now*: one key, or every waiting key when `key_hash` is None."""

    key_hash: str | None = None


class DigestReleaseOut(BaseModel):
    """How many keys were told to release."""

    keys: int


class DigestOptionOut(BaseModel):
    digest_name: str
    flow_id: str
    flow_name: str


class DigestOptionPage(BaseModel):
    items: list[DigestOptionOut] = []


async def _digest_trigger(conn: AsyncConnection, trigger_id: str) -> Any:
    row = (
        await conn.execute(
            text(
                "SELECT id, config FROM triggers WHERE id = CAST(:id AS uuid) AND type = 'digest'"
            ),
            {"id": trigger_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"digest trigger {trigger_id} not found")
    return row


@studio_flows_router.get("/triggers/{trigger_id}/digest")
async def get_digest_waiting(trigger_id: str, ctx: WorkspaceDep, deps: DepsDep) -> DigestWaitingOut:
    """A11: the digest's waiting keys — count, first and last item, and when
    the release rule says each goes. The editor's trigger panel polls it, and
    the deactivate dialog reads `waiting_items` for "N items are waiting"."""
    async with _tx(deps, ctx.workspace_id) as conn:
        trigger = await _digest_trigger(conn, trigger_id)
        config = dict(trigger.config or {})
        name = str(config.get("digest_name") or "")
        rows = await waiting_digest_keys(conn, [name])
    settings = digest_settings_from_config(config, flow_id="", trigger_id=str(trigger.id))
    keys = [
        DigestKeyOut(
            key=str(row.key),
            key_hash=str(row.key_hash),
            count=int(row.count),
            first_at=row.first_at,
            last_at=row.last_at,
            release_at=(
                row.last_at
                if int(row.count) >= settings.max_items
                else release_due_at(first_at=row.first_at, last_at=row.last_at, settings=settings)
            ),
        )
        for row in rows
    ]
    return DigestWaitingOut(
        trigger_id=str(trigger.id),
        digest_name=name,
        waiting_items=sum(key.count for key in keys),
        keys=keys,
    )


@studio_flows_router.post("/triggers/{trigger_id}/digest/release", status_code=202)
async def release_digest(
    trigger_id: str, body: DigestReleaseIn, ctx: WorkspaceDep, deps: DepsDep
) -> DigestReleaseOut:
    """A11 *Release now*: signal `release_now` to one key's workflow, or to
    every waiting key's. The release itself is the workflow's, so this answers
    202 and the panel's next poll shows the count going down."""
    if deps.temporal is None:
        raise ApiError(503, "unavailable", "the workflow engine is unavailable — try again")
    async with _tx(deps, ctx.workspace_id) as conn:
        trigger = await _digest_trigger(conn, trigger_id)
        name = str((trigger.config or {}).get("digest_name") or "")
        rows = await waiting_digest_keys(conn, [name])
        hashes = [str(row.key_hash) for row in rows]
        if body.key_hash is not None:
            if body.key_hash not in hashes:
                raise ApiError(404, "not_found", "nothing is waiting under that key")
            hashes = [body.key_hash]
        # Releasing starts runs on the author's say-so, ahead of the rule they
        # set — an editor action worth a row, like activating the flow.
        await record_audit(
            conn,
            ctx,
            action="digest.release",
            target_type="trigger",
            target_id=trigger_id,
            metadata={"digest": name, "keys": len(hashes)},
        )
    await release_digest_now(deps.temporal, ctx.workspace_id, name, hashes)
    return DigestReleaseOut(keys=len(hashes))


@studio_flows_router.get("/digests")
async def list_digests(ctx: WorkspaceDep, deps: DepsDep) -> DigestOptionPage:
    """The workspace's active digests, for the Add to Digest picker (A7)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = await active_digests(conn)
    return DigestOptionPage(
        items=[
            DigestOptionOut(
                digest_name=str(row.digest_name),
                flow_id=str(row.flow_id),
                flow_name=str(row.flow_name),
            )
            for row in rows
        ]
    )


async def _next_fire_at(deps: DepsDep, schedule_id: Any) -> datetime | None:
    """When the Schedule behind a time-based trigger fires next, or None for
    the kinds that have no Schedule (webhook) and whenever Temporal cannot
    answer."""
    if not schedule_id or deps.temporal is None:
        return None
    with contextlib.suppress(Exception):
        description = await deps.temporal.get_schedule_handle(str(schedule_id)).describe()
        upcoming = description.info.next_action_times
        if upcoming:
            return upcoming[0]
    return None


@studio_flows_router.get("/flows/{flow_id}/gates")
async def list_gates(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> PromotionGatePage:
    """The eval suites attached to this flow as publish gates (P7.5)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT g.suite_id, s.name AS suite_name, g.threshold"
                    " FROM promotion_gates g JOIN eval_suites s ON s.id = g.suite_id"
                    " WHERE g.flow_id = :fid ORDER BY s.name"
                ),
                {"fid": flow_id},
            )
        ).all()
    return PromotionGatePage(
        items=[
            PromotionGateOut(
                suite_id=str(row.suite_id),
                suite_name=row.suite_name,
                threshold=float(row.threshold),
            )
            for row in rows
        ]
    )


@studio_flows_router.put("/flows/{flow_id}/gates/{suite_id}")
async def upsert_gate(
    flow_id: str, suite_id: str, body: PromotionGateIn, ctx: WorkspaceDep, deps: DepsDep
) -> PromotionGateOut:
    """Attach an eval suite as a publish gate (or update its threshold).
    Publishing then blocks unless the suite scores `>= threshold`."""
    if not 0.0 <= body.threshold <= 1.0:
        raise ApiError(422, "validation_error", "threshold must be between 0 and 1")
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        suite = (
            await conn.execute(
                text("SELECT name, flow_id FROM eval_suites WHERE id = :id"), {"id": suite_id}
            )
        ).first()
        if suite is None:
            raise ApiError(404, "not_found", f"eval suite {suite_id} not found")
        # `03-catalogue.md` section 9: a suite that belongs to a flow gates that
        # flow only. A shared suite (no flow) may gate any flow.
        if suite.flow_id is not None and str(suite.flow_id) != flow_id:
            raise ApiError(422, "validation_error", "This test suite belongs to another workflow")
        await conn.execute(
            text(
                "INSERT INTO promotion_gates (workspace_id, flow_id, suite_id, threshold)"
                " VALUES (:ws, :flow_id, :suite_id, :threshold)"
                " ON CONFLICT (flow_id, suite_id)"
                " DO UPDATE SET threshold = EXCLUDED.threshold"
            ),
            {
                "ws": ctx.workspace_id,
                "flow_id": flow_id,
                "suite_id": suite_id,
                "threshold": body.threshold,
            },
        )
    return PromotionGateOut(suite_id=suite_id, suite_name=suite.name, threshold=body.threshold)


@studio_flows_router.delete("/flows/{flow_id}/gates/{suite_id}", status_code=204)
async def remove_gate(flow_id: str, suite_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Detach an eval suite from this flow's publish gate. Idempotent."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        await conn.execute(
            text("DELETE FROM promotion_gates WHERE flow_id = :flow_id AND suite_id = :suite_id"),
            {"flow_id": flow_id, "suite_id": suite_id},
        )
    return Response(status_code=204)


# -- version history + rollback (P9.1) ----------------------------------------


_VERSION_COLUMNS = (
    "v.version, v.status, v.eval_score, v.published_by, v.published_at,"
    " v.created_at, (v.id = f.active_version_id) AS active, v.note,"
    " u.display_name AS published_by_name"
)
_VERSION_FROM = (
    " FROM flow_versions v JOIN flows f ON f.id = v.flow_id"
    " LEFT JOIN users u ON u.id = v.published_by"
    " WHERE v.flow_id = :fid AND f.workspace_id = :ws"
)


def _version_out(row: Any) -> FlowVersionOut:
    return FlowVersionOut(
        version=row.version,
        status=row.status,
        eval_score=float(row.eval_score) if row.eval_score is not None else None,
        published_by=str(row.published_by) if row.published_by is not None else None,
        published_by_name=row.published_by_name,
        published_at=row.published_at,
        created_at=row.created_at,
        active=bool(row.active),
        note=row.note,
    )


#: Version clarity D2: the history's filter, in the words the dialog uses.
#: "Published" counts archived versions, which passed their gate once.
_VERSION_FILTERS: dict[str, str] = {
    "all": "",
    "published": " AND v.status IN ('published', 'archived')",
    "gate_failed": " AND v.status = 'blocked'",
}


@studio_flows_router.get("/flows/{flow_id}/versions")
async def list_flow_versions(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    status: Literal["all", "published", "gate_failed"] = "all",
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> FlowVersionPage:
    """The flow's immutable version history, newest first (P9.1).

    Version clarity D2: `status` filters, and `limit` pages (keyset on the
    version number: `before` = the last page's `next_before`). A paged request
    also gets `pinned`, the live and the newest version regardless of the
    filter, and those two are not repeated in `items`. Without `limit` the
    answer is every version, as before, for the pickers that need them all."""
    where = _VERSION_FILTERS[status]
    params: dict[str, Any] = {"fid": flow_id, "ws": ctx.workspace_id}
    pinned: list[FlowVersionOut] = []
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        if limit is not None:
            pinned_rows = (
                await conn.execute(
                    text(
                        f"SELECT {_VERSION_COLUMNS}{_VERSION_FROM}"
                        " AND (v.id = f.active_version_id OR v.version ="
                        " (SELECT max(version) FROM flow_versions WHERE flow_id = :fid))"
                        " ORDER BY v.version DESC"
                    ),
                    params,
                )
            ).all()
            pinned = [_version_out(row) for row in pinned_rows]
            if pinned:
                where += " AND v.version <> ALL(:pinned)"
                params["pinned"] = [version.version for version in pinned]
        if before is not None:
            where += " AND v.version < :before"
            params["before"] = before
        page = f" LIMIT {limit + 1}" if limit is not None else ""
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_VERSION_COLUMNS}{_VERSION_FROM}{where} ORDER BY v.version DESC{page}"
                ),
                params,
            )
        ).all()
    more = limit is not None and len(rows) > limit
    items = [_version_out(row) for row in (rows[:limit] if limit is not None else rows)]
    return FlowVersionPage(
        items=items,
        pinned=pinned,
        next_before=items[-1].version if more and items else None,
    )


@studio_flows_router.get("/flows/{flow_id}/versions/{version}")
async def get_flow_version(
    flow_id: str, version: int, ctx: WorkspaceDep, deps: DepsDep
) -> FlowVersionDetailOut:
    """One version with its frozen definition — the diff view's data source."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        row = (
            await conn.execute(
                text(
                    f"SELECT v.definition, {_VERSION_COLUMNS}{_VERSION_FROM} AND v.version = :ver"
                ),
                {"fid": flow_id, "ws": ctx.workspace_id, "ver": version},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no version {version}")
    base = _version_out(row)
    return FlowVersionDetailOut(
        **base.model_dump(), definition=FlowDefinition.model_validate(row.definition)
    )


class AgentDriftOut(BaseModel):
    """CE20: one agent the live version pinned that has moved on since."""

    #: Where it is named: a node id, or `node#members[i]` for a member.
    place: str
    node_id: str
    member_index: int | None
    agent_id: str
    agent_name: str
    #: The agent version the live flow version runs.
    pinned_version: int
    #: The agent's version now — what the next Publish pins.
    current_version: int


class AgentDriftListOut(BaseModel):
    items: list[AgentDriftOut]


@studio_flows_router.get("/flows/{flow_id}/agent-drift")
async def get_agent_drift(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> AgentDriftListOut:
    """CE20: the agents the live version pinned that have a newer active
    version. Publishing picks them up; until then the live flow runs the pinned
    ones. Empty for a flow with no live version, or one published before pins."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        live = await _fetch_published_definition(conn, ctx.workspace_id, flow_id)
        if live is None:
            return AgentDriftListOut(items=[])
        pins = agent_pins(live.model_dump(mode="json", by_alias=True))
        if not pins:
            return AgentDriftListOut(items=[])
        rows = await conn.execute(
            text(
                "SELECT a.id, a.name, av.version AS current_version,"
                " pv.id AS pinned_id, pv.version AS pinned_version"
                " FROM agents a"
                " JOIN agent_versions av ON av.id = a.active_version_id"
                " JOIN agent_versions pv ON pv.agent_id = a.id"
                " WHERE a.workspace_id = :ws AND pv.id = ANY(CAST(:pins AS uuid[]))"
            ),
            {
                "ws": ctx.workspace_id,
                "pins": sorted({version for _, version in pins.values() if _is_uuid(version)}),
            },
        )
        found = {(str(row.id), str(row.pinned_id)): row for row in rows}
    items: list[AgentDriftOut] = []
    for place, (agent_id, version_id) in sorted(pins.items()):
        row = found.get((agent_id, version_id))
        if row is None or row.current_version == row.pinned_version:
            continue
        node_id, _, member = place.partition("#members[")
        items.append(
            AgentDriftOut(
                place=place,
                node_id=node_id,
                member_index=int(member.rstrip("]")) if member else None,
                agent_id=agent_id,
                agent_name=row.name,
                pinned_version=row.pinned_version,
                current_version=row.current_version,
            )
        )
    return AgentDriftListOut(items=items)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


class VersionDeleteIn(BaseModel):
    """Version clarity D3a: which versions to delete, with their runs."""

    versions: list[int] = Field(min_length=1, max_length=500)
    #: Say what would go and what stays, and delete nothing — the numbers the
    #: editor's confirm shows.
    preview: bool = False


class VersionRefusalOut(BaseModel):
    version: int
    #: Why it stays, as a sentence: "it is live".
    reason: str


class VersionDeleteOut(BaseModel):
    #: Deleted — or, on a preview, what would be.
    deleted: list[int]
    refused: list[VersionRefusalOut]
    #: The runs those versions made, which go with them.
    runs: int
    first_run_at: datetime | None = None
    last_run_at: datetime | None = None
    #: Finished eval and gate runs on those versions, which go too.
    eval_runs: int = 0
    preview: bool = False


@studio_flows_router.post("/flows/{flow_id}/versions/delete")
async def delete_flow_versions(
    flow_id: str, body: VersionDeleteIn, ctx: WorkspaceDep, deps: DepsDep
) -> VersionDeleteOut:
    """Version clarity D3a: delete versions **and every run they made** —
    `version_cleanup` has the refusal rules, `run_cascade` the cascade
    (privacy erase's). Each version is judged on its own: the refused ones say
    why, the rest are deleted. Version numbers are never reused. Audited by the
    handler as `flow.versions_delete`, with the versions and the run count.
    `preview` answers the same question and deletes nothing."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        # Serialize with publish and rollback (the same lock): the newest
        # version can't change between judging and deleting.
        await conn.execute(text("SELECT id FROM flows WHERE id = :id FOR UPDATE"), {"id": flow_id})
        plan = await plan_version_cleanup(conn, flow_id=flow_id, versions=body.versions)
        deleted = RunsDeleted()
        if not body.preview and plan.deletable:
            deleted = await apply_version_cleanup(conn, flow_id=flow_id, plan=plan)
            await record_audit(
                conn,
                ctx,
                action="flow.versions_delete",
                target_type="flow",
                target_id=flow_id,
                metadata={
                    "versions": plan.deletable,
                    "runs": deleted.runs,
                    "eval_runs": plan.eval_runs,
                    "refused": {str(version): why for version, why in plan.refused.items()},
                },
            )
    if deleted.runs or deleted.asset_storage_keys:
        await reclaim_run_objects(
            deps.object_store, ctx.workspace_id, plan.run_ids, deleted.asset_storage_keys
        )
    return VersionDeleteOut(
        deleted=plan.deletable,
        refused=[
            VersionRefusalOut(version=version, reason=why) for version, why in plan.refused.items()
        ],
        runs=len(plan.run_ids),
        first_run_at=plan.first_run_at,
        last_run_at=plan.last_run_at,
        eval_runs=plan.eval_runs,
        preview=body.preview,
    )


@studio_flows_router.post("/flows/{flow_id}/versions/{version}/rollback")
async def rollback_flow_version(
    flow_id: str,
    version: int,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    """Roll back = **republish an older version through the gate** (§WS7):
    copy the target version's definition into the draft and stage a *new*
    candidate version via the shared publish core — the P7.5 promotion gate
    applies exactly as on publish, and the old row itself never mutates. Only
    a `published` (gate-passed), non-active version is a valid target."""
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        target = (
            await conn.execute(
                text(
                    "SELECT v.id, v.status, v.definition, (v.id = f.active_version_id) AS active"
                    " FROM flow_versions v JOIN flows f ON f.id = v.flow_id"
                    " WHERE v.flow_id = :fid AND v.version = :ver"
                ),
                {"fid": flow_id, "ver": version},
            )
        ).first()
        if target is None:
            raise ApiError(404, "not_found", f"flow {flow_id} has no version {version}")
        if target.active:
            raise ApiError(409, "conflict", f"version {version} is already live")
        if target.status != "published":
            raise ApiError(
                409,
                "conflict",
                f"version {version} never passed its gate; only published versions"
                " can be rolled back to",
            )
        # C2a: a rollback rewrites the draft, so it is the lock holder's to make.
        await check_edit_lock(conn, flow_id, edit_session, _session_user_id(ctx))
        # CE19: the draft never holds agent pins; the republished version
        # keeps the target's, so it runs the agent versions it ran before.
        target_definition = FlowDefinition.model_validate(target.definition)
        draft = strip_agent_pins(target_definition).model_dump(mode="json", by_alias=True)
        # D10: a version from before LA1 comes back with its blank members
        # made agents, so it passes the publish gate like the draft would.
        await materialize_blank_members(conn, ctx.workspace_id, draft, flow.name)
        await record_draft_revision(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            definition=draft,
            source="rollback",
            author_id=_session_user_id(ctx),
        )
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
                " updated_at = now() WHERE id = :id"
            ),
            {"definition": json.dumps(draft), "id": flow_id},
        )
        staged = await stage_publish(
            conn,
            ctx=ctx,
            db=deps.db,
            registry=deps.registry,
            temporal=deps.temporal,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            published_by=_session_user_id(ctx),
            keep_agent_pins_from=target_definition,
            authz=authz,
        )
        # SEC-H1 minimum event set: rollback is auditable.
        await record_audit(
            conn,
            ctx,
            action="flow.rollback",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "target_version": version,
                "staged_version": staged.version,
                "gated": staged.status == "pending_gate",
            },
        )
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    await dispatch_promotion(deps.temporal_system, staged)
    return _flow_out(row)


@studio_flows_router.post("/flows/{flow_id}/versions/{version}/restore")
async def restore_flow_version(
    flow_id: str,
    version: int,
    body: DraftRestoreIn,
    ctx: WorkspaceDep,
    deps: DepsDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    """Restore to draft (version clarity B1): copy version N's definition into
    the draft and **publish nothing** — the live version and the triggers stay
    as they are until the author publishes. Unlike rollback (which republishes)
    any version is a valid source, gate-failed ones included: restoring a
    blocked version to fix it is the point. It is a draft edit, so it records a
    `restore` revision (the draft it replaces stays in Draft history) and a
    code-managed flow needs the B4 override. Only this flow's draft is written:
    the drafts of the children it runs are left as they are."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        row = (
            await conn.execute(
                text("SELECT v.definition" + _VERSION_FROM + " AND v.version = :ver"),
                {"fid": flow_id, "ws": ctx.workspace_id, "ver": version},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no version {version}")
    return await _restore_draft(
        flow_id,
        # CE19: a draft follows its agents' latest versions, so no pins.
        strip_agent_pins(FlowDefinition.model_validate(row.definition)),
        body,
        ctx,
        deps,
        restored_from=None,
        action="flow.version_restore",
        metadata={"version": version},
        edit_session=edit_session,
    )


# -- schedule preview (version clarity D1a) ----------------------------------------


class SchedulePreviewIn(BaseModel):
    """The schedule trigger's cron and timezone as they are on screen — the
    draft's, unsaved edits included."""

    cron: str = Field(max_length=200)
    timezone: str | None = Field(default=None, max_length=64)


class SchedulePreviewOut(BaseModel):
    #: The next fire times, UTC, soonest first. Nominal: jitter not applied.
    next_runs: list[datetime]
    timezone: str


@studio_flows_router.post("/flows/{flow_id}/schedule-preview")
async def preview_flow_schedule(
    flow_id: str, body: SchedulePreviewIn, ctx: WorkspaceDep, deps: DepsDep
) -> SchedulePreviewOut:
    """ "Next runs" for a schedule trigger, before anything is activated: the
    times Temporal itself would fire this cron in this timezone. Nothing fires
    and nothing is saved. 422 `invalid_cron` with Temporal's own reason."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
    times = await preview_schedule_times(deps.temporal, cron=body.cron, timezone=body.timezone)
    return SchedulePreviewOut(next_runs=times, timezone=body.timezone or "UTC")


# -- poll sample (version clarity D1b) ----------------------------------------------


class PollSampleOut(BaseModel):
    """What "Fetch sample now" found at the trigger's source, on the draft."""

    #: The items that passed the trigger's filter, at most 20.
    items: list[dict[str, Any]]
    #: What one run would start with: all of `items` in batch mode, the first
    #: in per-item mode. This is what "Use as test data" keeps.
    run_items: list[dict[str, Any]]
    #: How many items the response held, before the filter and the cap.
    total: int
    filtered_count: int = 0
    filter_error: str | None = None
    #: The fetch failed: the sanitized message a live fire would record.
    error: str | None = None


@studio_flows_router.post("/flows/{flow_id}/steps/{node_id}/poll-sample")
async def sample_poll_trigger(
    flow_id: str, node_id: str, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> PollSampleOut:
    """ "Fetch sample now": fetch a polling trigger's source once, on the
    worker, from the **saved** draft, and say what came back. Nothing is
    published or registered, no run starts, and the trigger's dedupe state is
    never read or written (`PipelineActivities.sample_poll`), so a live
    trigger still fires on an item a sample has shown. The saved draft rather
    than the screen: the fetch resolves the node's credentials, and those are
    bound to what the draft stores. Editor role (the matrix), budget and the
    step-test rate, like any author-pressed outbound request."""
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        if not flow.draft_definition:
            raise ApiError(409, "conflict", f"flow {flow_id} has no draft definition")
        definition = FlowDefinition.model_validate(flow.draft_definition)
        node = next((n for n in definition.nodes if n.id == node_id), None)
        if node is None:
            raise ApiError(404, "not_found", f"step {node_id!r} is not in this workflow")
        spec = (await declarative_trigger_specs_on(conn, ctx.workspace_id)).get(node.type)
        if spec is None and TRIGGER_NODE_KINDS.get(node.type) != "polling":
            raise ApiError(422, "validation_error", f"step {node_id!r} is not a polling trigger")
        await check_budget(conn, ctx.workspace_id)
    await _check_code_run_rate(request, ctx.workspace_id, bucket="pollsample")
    outcome: PollSampleOutcome = await deps.temporal.execute_workflow(
        PollSampleWorkflow.run,
        PollSampleInput(
            workspace_id=ctx.workspace_id,
            config=trigger_config_payload(node, kind="polling", spec=spec),
        ),
        id=f"poll-sample-{uuid7()}",
        task_queue=TQ_IO,
        execution_timeout=_STEP_TEST_TIMEOUT,
    )
    return PollSampleOut.model_validate(outcome.model_dump())


# -- edit lock (version clarity C2a) ---------------------------------------------


def _require_edit_session(edit_session: str | None) -> str:
    if not edit_session:
        raise ApiError(422, "validation_error", f"the {SESSION_HEADER} header names the editor tab")
    return edit_session


def _require_user(ctx: WorkspaceContext) -> str:
    user_id = _session_user_id(ctx)
    if user_id is None:
        raise ApiError(403, "forbidden", "only a signed-in person can hold an edit lock")
    return user_id


@studio_flows_router.post("/flows/{flow_id}/edit-lock")
async def acquire_flow_edit_lock(
    flow_id: str, ctx: WorkspaceDep, deps: DepsDep, edit_session: EditSessionDep = None
) -> EditLockOut:
    """Acquire or renew this tab's edit lock (every ~20 s while the author is
    active). Held by someone else: 200 with `held: false` and the holder — the
    editor goes read-only; it is not an error to be second."""
    session = _require_edit_session(edit_session)
    user_id = _require_user(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        held, lock = await acquire_edit_lock(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            user_id=user_id,
            session_id=session,
        )
    return _edit_lock_out(lock, held=held)


@studio_flows_router.delete("/flows/{flow_id}/edit-lock", status_code=204)
async def release_flow_edit_lock(
    flow_id: str, ctx: WorkspaceDep, deps: DepsDep, edit_session: EditSessionDep = None
) -> Response:
    """Let go on leaving the editor (a `keepalive` fetch on `pagehide`). A
    release from a tab that doesn't hold the lock changes nothing."""
    session = _require_edit_session(edit_session)
    user_id = _require_user(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        await release_edit_lock(conn, flow_id=flow_id, session_id=session, user_id=user_id)
    return Response(status_code=204)


@studio_flows_router.post("/flows/{flow_id}/edit-lock/take-over")
async def take_over_flow_edit_lock(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    edit_session: EditSessionDep = None,
) -> EditLockOut:
    """Take the lock from someone who stopped renewing it (stale), or — holding
    `override:edit-lock` (admin by default) — at any time. 409 while it is live
    for anyone else. Audited."""
    session = _require_edit_session(edit_session)
    user_id = _require_user(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        previous, taken = await take_over_edit_lock(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=flow_id,
            user_id=user_id,
            session_id=session,
            # Phase 2 (A6) narrows this to `can_on` with the flow's project.
            is_admin=authz.can("override:edit-lock"),
        )
        await record_audit(
            conn,
            ctx,
            action="flow.edit_lock_takeover",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "from_user_id": previous.user_id if previous else None,
                "was_stale": previous.stale if previous else None,
            },
        )
    return _edit_lock_out(taken, held=True)


# -- draft history ---------------------------------------------------------------

_DRAFT_COLUMNS = (
    "d.id, d.source, d.author_id, d.summary, d.restored_from, d.created_at, d.updated_at,"
    " u.display_name AS author_name"
)
_DRAFT_FROM = (
    " FROM flow_draft_revisions d LEFT JOIN users u ON u.id = d.author_id"
    " WHERE d.flow_id = :fid AND d.workspace_id = :ws"
)


def _draft_out(row: Any) -> DraftRevisionOut:
    return DraftRevisionOut(
        id=str(row.id),
        source=row.source,
        author_id=str(row.author_id) if row.author_id is not None else None,
        author_name=row.author_name,
        summary=row.summary or {},
        restored_from=str(row.restored_from) if row.restored_from is not None else None,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _fetch_draft_revision(
    conn: AsyncConnection, ctx: WorkspaceContext, flow_id: str, revision_id: str
) -> tuple[DraftRevisionOut, FlowDefinition]:
    _page_query(1, revision_id)  # a malformed id is a 422, not a 500
    row = (
        await conn.execute(
            text(f"SELECT d.definition, {_DRAFT_COLUMNS}{_DRAFT_FROM} AND d.id = :rev"),
            {"fid": flow_id, "ws": ctx.workspace_id, "rev": revision_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no draft revision {revision_id}")
    try:
        definition = FlowDefinition.model_validate(row.definition)
    except ValidationError as error:
        raise ApiError(
            409, "revision_unreadable", "this revision no longer reads as a flow definition"
        ) from error
    return _draft_out(row), definition


@studio_flows_router.get("/flows/{flow_id}/drafts")
async def list_draft_revisions(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
) -> DraftRevisionPage:
    """The draft's checkpoints, newest first (uuid7 ids are time-ordered), with
    the publishes that fall inside the page's span for the list's markers."""
    limit, cursor = _page_query(limit, cursor)
    params: dict[str, Any] = {"fid": flow_id, "ws": ctx.workspace_id, "limit": limit}
    after = ""
    if cursor is not None:
        after = " AND d.id < :cursor"
        params["cursor"] = cursor
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_DRAFT_COLUMNS}{_DRAFT_FROM}{after} ORDER BY d.id DESC LIMIT :limit"
                ),
                params,
            )
        ).all()
        next_cursor = str(rows[-1].id) if len(rows) == limit else None
        # The span: from this page's oldest checkpoint (or the beginning, on the
        # last page) up to the previous page's oldest (or now, on the first).
        span = ["v.flow_id = :fid"]
        if next_cursor is not None:
            span.append("v.published_at >= :lower")
            params["lower"] = rows[-1].created_at
        if cursor is not None:
            span.append(
                "v.published_at < (SELECT created_at FROM flow_draft_revisions WHERE id = :cursor)"
            )
        markers = (
            await conn.execute(
                text(
                    "SELECT v.version, v.status, v.published_at FROM flow_versions v"
                    f" WHERE {' AND '.join(span)} ORDER BY v.published_at DESC"
                ),
                params,
            )
        ).all()
    return DraftRevisionPage(
        items=[_draft_out(row) for row in rows],
        published=[
            DraftPublishMarkerOut(version=m.version, status=m.status, published_at=m.published_at)
            for m in markers
        ],
        next_cursor=next_cursor,
    )


@studio_flows_router.get("/flows/{flow_id}/drafts/{revision_id}")
async def get_draft_revision(
    flow_id: str, revision_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> DraftRevisionDetailOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        revision, definition = await _fetch_draft_revision(conn, ctx, flow_id, revision_id)
    return DraftRevisionDetailOut(**revision.model_dump(), definition=definition)


@studio_flows_router.post("/flows/{flow_id}/drafts/{revision_id}/restore")
async def restore_draft_revision(
    flow_id: str,
    revision_id: str,
    body: DraftRestoreIn,
    ctx: WorkspaceDep,
    deps: DepsDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    """Put a revision's whole draft back. A restore is an edit like any other:
    it writes through the save path and records its own `restore` revision, so
    the draft it replaces stays in history and the restore can be undone."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        _, definition = await _fetch_draft_revision(conn, ctx, flow_id, revision_id)
    return await _restore_draft(
        flow_id,
        definition,
        body,
        ctx,
        deps,
        restored_from=revision_id,
        action="flow.draft_restore",
        metadata={"revision_id": revision_id},
        edit_session=edit_session,
    )


@studio_flows_router.post("/flows/{flow_id}/drafts/{revision_id}/restore-step")
async def restore_draft_step(
    flow_id: str,
    revision_id: str,
    body: DraftRestoreStepIn,
    ctx: WorkspaceDep,
    deps: DepsDep,
    edit_session: EditSessionDep = None,
) -> StudioFlowOut:
    """Put one step back as it was in a revision: its params, settings,
    credentials and note (the canvas position stays where it is now). A step
    deleted since comes back with the revision's connections whose other end
    still exists."""
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        _, past = await _fetch_draft_revision(conn, ctx, flow_id, revision_id)
    node = next((n for n in past.nodes if n.id == body.node_id), None)
    if node is None:
        raise ApiError(404, "not_found", f"revision {revision_id} has no step {body.node_id!r}")
    if not current.draft_definition:
        raise ApiError(409, "conflict", "the flow has no draft to restore a step into")
    draft = FlowDefinition.model_validate(current.draft_definition)
    present = next((n for n in draft.nodes if n.id == node.id), None)
    if present is not None:
        draft.nodes = [
            node.model_copy(update={"position": present.position}) if n.id == node.id else n
            for n in draft.nodes
        ]
    else:
        from tamtree_server.declarative_extensions import resolve_node_manifests

        ids = {n.id for n in draft.nodes} | {node.id}
        draft.nodes = [*draft.nodes, node]
        draft.connections = [
            *draft.connections,
            *(
                c
                for c in past.connections
                if node.id in (c.from_node, c.to_node)
                and c.from_node in ids
                and c.to_node in ids
                and c not in draft.connections
            ),
        ]
        manifests = await resolve_node_manifests(
            deps.registry, workspace_id=ctx.workspace_id, engine=deps.db
        )
        try:
            draft.nodes_in_order = compute_execution_order(draft, manifests)
        except FlowValidationError as error:
            raise FlowValidationApiError(error.issues) from error
    return await _restore_draft(
        flow_id,
        draft,
        body,
        ctx,
        deps,
        restored_from=revision_id,
        action="flow.draft_restore",
        metadata={"revision_id": revision_id},
        edit_session=edit_session,
    )


async def _restore_draft(
    flow_id: str,
    definition: FlowDefinition,
    body: DraftRestoreIn,
    ctx: WorkspaceContext,
    deps: V1Deps,
    *,
    restored_from: str | None,
    action: str,
    metadata: dict[str, Any],
    edit_session: str | None = None,
) -> StudioFlowOut:
    """Write `definition` into the draft as a `restore` revision — a hand edit,
    so it passes the save path's checks — and audit it. Never publishes."""
    await validate_definition_for_workspace(
        definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
    )
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        await check_edit_lock(conn, flow_id, edit_session, _session_user_id(ctx))
        await _guard_draft_write(conn, current, definition, body.override_managed, deps)
        # D10: an older version or draft revision with blank members is
        # restored with them made agents (LA8's legacy conversion).
        raw = definition.model_dump(mode="json", by_alias=True)
        if await materialize_blank_members(conn, ctx.workspace_id, raw, current.name):
            definition = FlowDefinition.model_validate(raw)
        await _write_draft(
            conn, ctx, deps, flow_id, definition, source="restore", restored_from=restored_from
        )
        await record_audit(
            conn,
            ctx,
            action=action,
            target_type="flow",
            target_id=flow_id,
            metadata=metadata,
        )
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    return _flow_out(row)


# -- draft test-run ------------------------------------------------------------


async def _refuse_unpublished_children(
    conn: AsyncConnection,
    definition: FlowDefinition,
    *,
    start_node_id: str | None = None,
    executes: set[str] | None = None,
) -> None:
    """Issues batch 2 #1: refuse a test-run whose Crew / Sub-workflow / Loop
    steps name a child flow with no published version, before a run row
    exists. Only the steps that will execute count: a pinned step is
    precompleted and a "run from here" plans its downstream alone — the same
    cut `load_execution_plan` makes."""
    if executes is None:
        executes = {node.id for node in definition.nodes}
    planned = definition.model_dump(mode="json")
    planned["nodes"] = [
        node
        for node in planned["nodes"]
        if node["id"] in executes
        and (node["id"] == start_node_id or not definition.pinned_data.get(node["id"]))
    ]
    missing = await unpublished_child_flows(conn, planned)
    if missing:
        message, detail = unpublished_children_message(missing)
        raise ApiError(409, "conflict", message, detail=detail)


async def _case_fixture(
    deps: V1Deps,
    ctx: WorkspaceContext,
    flow_id: str,
    case_id: str,
    definition: FlowDefinition,
) -> Any:
    """A test case of this flow as a run's data source (4.1/4.2): its
    `FlowFixture` — mocks, trigger items, variables and live list. Refused
    (409 `case_incompatible`) when it no longer fits `definition`, the flow
    it would run (test-case-configuration K4): the run would fail partway."""
    async with _tx(deps, ctx.workspace_id) as conn:
        raw_fixture = (
            await conn.execute(
                text(
                    "SELECT c.fixture FROM eval_cases c JOIN eval_suites s ON s.id = c.suite_id"
                    " WHERE c.id = :id AND s.flow_id = :flow"
                ),
                {"id": case_id, "flow": flow_id},
            )
        ).scalar_one_or_none()
    if raw_fixture is None:
        raise ApiError(404, "not_found", "that test case is not one of this flow's")
    from tamtree_evals import FlowFixture  # the evals pack may be absent on a kernel boot

    from tamtree_server.case_issues import case_issues, incompatible_message

    fixture = FlowFixture.model_validate(raw_fixture)
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    issues = case_issues(fixture, definition, manifests)
    if issues:
        raise ApiError(
            409,
            "case_incompatible",
            incompatible_message(issues),
            detail=[issue.message for issue in issues],
        )
    return fixture


def _fixture_mocks(fixture: Any, start_node_id: str | None) -> dict[str, StepMock]:
    """A case's mocks as run options, minus the step under test (it runs) and
    the steps it unpinned (`replay: false`, send-plan D10)."""
    from tamtree_evals import replayed_mocks  # only called with a case's fixture

    return {
        node: StepMock(port=mock.port, items=mock.items)
        for node, mock in replayed_mocks(fixture).items()
        if node != start_node_id
    }


def _fixture_overrides(fixture: Any) -> dict[str, dict[str, Any]]:
    """A case's kept settings as run options, minus those of the steps it
    unpinned from a recording: they run with the draft's (send-plan D10)."""
    from tamtree_evals import applied_overrides  # only called with a case's fixture

    return applied_overrides(fixture)


def _target_describer(registry: Any) -> TargetDescriber:
    """Send plan S3: each node's optional `describe_target(params)` (SDK 2.11.0),
    looked up by node type. A node without it, or whose hook fails or answers
    nothing useful, has no target: the editor then shows the step's name only.
    A plugin's bug here must not take the run plan down with it."""
    nodes = registry.nodes()

    def describe(node_type: str, params: Mapping[str, Any]) -> str | None:
        hook = getattr(nodes.get(node_type), "describe_target", None)
        if hook is None:
            return None
        try:
            target = hook(params)
        except Exception:
            return None
        return target if isinstance(target, str) and target.strip() else None

    return describe


def _case_owns_trigger(definition: FlowDefinition, manifests: Mapping[str, Any]) -> FlowDefinition:
    """The draft as a run on a picked test case sees it: without any trigger's
    pin. A trigger's pin holds the values typed on its panel for runs with no
    case picked; once a case is picked, its trigger items (or its "no data")
    are what the run starts with, so the pin must not precomplete the trigger
    in a partial run or ride along anywhere else (manual-trigger-panel D1)."""
    triggers = {
        node.id
        for node in definition.nodes
        if (manifest := manifests.get(node.type)) is not None and manifest.kind == "trigger"
    }
    if not triggers & set(definition.pinned_data):
        return definition
    return definition.model_copy(
        update={
            "pinned_data": {
                node_id: items
                for node_id, items in definition.pinned_data.items()
                if node_id not in triggers
            }
        }
    )


async def _load_test_draft(
    deps: V1Deps, ctx: WorkspaceContext, flow_id: str
) -> tuple[Any, FlowDefinition]:
    """The flow row and its draft, refused for crew flows and stale skills."""
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        draft = flow.draft_definition or None
        if not draft:
            raise ApiError(409, "conflict", f"flow {flow_id} has no draft definition")
        definition = FlowDefinition.model_validate(draft)
        if definition.flow_type == "crew":
            raise ApiError(
                409,
                "conflict",
                "crew flows run through conversations, not a test run;"
                " start a conversation on this flow instead",
            )
        # A skill scan may have flipped since the draft was saved (P4.8).
        await _check_skill_attachments(conn, definition, deps.registry)
    return flow, definition


async def _plan_test_run(
    deps: V1Deps,
    ctx: WorkspaceContext,
    flow_id: str,
    definition: FlowDefinition,
    body: StudioTestRunIn | None,
    *,
    gate: bool = False,
) -> tuple[RunOptions, ScopedPlan, list[PlanStepOut], tuple[PlanGateOut | None, list[PlanGateOut]]]:
    """Resolve an editor run request into the engine's `RunOptions` and the
    plan it will run (Step Workbench 1.2/1.3). With `gate`, also the run
    panel's gate (continue-gating D1/D8): whether the start is blocked, and
    which starts are."""
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    start_node_id = body.start_node_id if body is not None else None
    fixture = (
        await _case_fixture(deps, ctx, flow_id, body.case_id, definition)
        if body is not None and body.case_id is not None
        else None
    )
    if body is not None and body.scope in ("step", "from") and start_node_id is None:
        raise ApiError(422, "validation_error", f"scope {body.scope!r} needs a start_node_id")
    recorded_ports: dict[str, dict[str, int]] = {}
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            options, plan = await resolve_run_options(
                conn,
                deps.object_store,
                definition,
                manifests,
                flow_id=flow_id,
                workspace_id=ctx.workspace_id,
                start_node_id=start_node_id,
                scope=body.scope if body is not None else None,
                source_run_id=body.source_run_id if body is not None else None,
                mocks=_fixture_mocks(fixture, start_node_id) if fixture is not None else None,
                variables=fixture.variables if fixture is not None else None,
                overrides=_fixture_overrides(fixture) if fixture is not None else None,
                live=[
                    *(body.live if body is not None else ()),
                    *(fixture.live if fixture is not None else ()),
                ],
                # The client says whether this is a dry run: a plain Run on the
                # Default case is live behind the run plan's confirm (O3),
                # Continue from here and Refresh input send their mode.
                dry_run=body.dry_run if body is not None else False,
                rerun=body.rerun if body is not None else (),
                stop_before=body.stop_before if body is not None else (),
                recorded_out=recorded_ports,
            )
        except RunPlanError as error:
            raise ApiError(error.status, error.code, str(error)) from error
        # resume-plan R5: what the source run recorded and cost, per step.
        recorded: dict[str, RecordedStep] = (
            await recorded_facts(conn, options.source_run_id) if options.source_run_id else {}
        )
    # …and what it ran, so a row can say which fields changed since.
    ran_definition: FlowDefinition | None = None
    if options.source_run_id:
        try:
            ran_definition = (await get_run_definition(options.source_run_id, ctx, deps)).definition
        except ApiError:
            ran_definition = None  # a pruned version or a pre-snapshot run: no diff to show
    steps = plan_steps(
        definition,
        manifests,
        plan,
        source_run_id=options.source_run_id,
        guarded=options.dry_run or (body is not None and body.simulate),
        live=options.live,
        describe_target=_target_describer(deps.registry),
        start_node_id=options.start_node_id,
        ran_definition=ran_definition,
        recorded=recorded,
        mocked=options.mocks,
    )
    # resume-plan R6: a step reused although it, or its input, changed since
    # the source run is recorded as stale on its row.
    options.stale = sorted(
        step.node_id
        for step in steps
        if step.how == "recorded" and (step.changed or step.input_changed)
    )
    blocked: PlanGateOut | None = None
    starts: list[PlanGateOut] = []
    if gate:
        planned = apply_step_overrides(definition, options.overrides)
        has_source = fixture is not None or options.source_run_id is not None
        if options.start_node_id is not None and options.resolved_scope == "from":
            blocked = start_gate(
                planned,
                manifests,
                plan,
                options.start_node_id,
                mocks=options.mocks,
                recorded=recorded_ports,
                has_source=has_source,
                rerun=options.rerun,
            )
        # A whole-draft run on a past run loads nothing it recorded, so its
        # starts can't be judged; the panel never asks for one (it starts
        # after the trigger instead).
        if not (options.source_run_id and options.resolved_scope == "flow"):
            starts = start_gates(
                planned,
                manifests,
                mocks=_fixture_mocks(fixture, None) if fixture is not None else {},
                recorded=recorded_ports,
                has_source=has_source,
            )
    return options, plan, steps, (blocked, starts)


@studio_flows_router.post("/flows/{flow_id}/run-plan")
async def run_plan(
    flow_id: str, ctx: WorkspaceDep, deps: DepsDep, body: StudioTestRunIn | None = None
) -> StudioRunPlanOut:
    """What a test-run with this body would do, without starting it (Step
    Workbench 1.2): every step and how it gets its output. Test step and
    Continue from here show it on hover, and confirm when a step is live."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    _, definition = await _load_test_draft(deps, ctx, flow_id)
    if body is not None and body.case_id is not None:
        definition = _case_owns_trigger(
            definition, {name: impl.manifest for name, impl in deps.registry.nodes().items()}
        )
    _, _, steps, (blocked, starts) = await _plan_test_run(
        deps, ctx, flow_id, definition, body, gate=True
    )
    return StudioRunPlanOut(plan=steps, blocked=blocked, starts=starts)


@studio_flows_router.post("/flows/{flow_id}/test-run", status_code=202)
async def test_run(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: MaybeAuthzDep,
    body: StudioTestRunIn | None = None,
) -> StudioTestRunOut:
    """Run the draft as it stands (§6.2 editor test-run). Returns 202
    immediately — the editor follows progress on `GET /api/runs/{id}/stream`.
    With `start_node_id` (P3.4) only that node and its downstream execute
    (`scope="from"`), or only that node and the upstream it needs
    (`scope="step"`, Step Workbench 1.2); pinned upstream outputs, and with
    `source_run_id` a past run's recorded outputs, are injected as
    pre-completed steps. The response carries the plan the run uses."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")

    flow, definition = await _load_test_draft(deps, ctx, flow_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        # R8: the draft has not been through a publish's check yet.
        await check_flow_references(conn, authz, definition)
    if body is not None and body.case_id is not None:
        definition = _case_owns_trigger(
            definition, {name: impl.manifest for name, impl in deps.registry.nodes().items()}
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # P4.9: 402 before the run
    await validate_definition_for_workspace(
        definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
    )
    # SEC-D3: a draft test-run reaches SubprocessToolRuntime without publishing —
    # gate Code nodes here too (core default allows all).
    await check_compute_entitlements(deps.db, ctx, registry=deps.registry, definition=definition)
    options, plan, steps, _ = await _plan_test_run(deps, ctx, flow_id, definition, body)
    start_node_id = options.start_node_id
    async with _tx(deps, ctx.workspace_id) as conn:
        await _refuse_unpublished_children(
            conn, definition, start_node_id=start_node_id, executes=set(plan.executes)
        )

    run_id = str(uuid7())
    snapshot_key = draft_definition_key(ctx.workspace_id, run_id)
    await deps.object_store.put_json(
        snapshot_key, definition.model_dump(mode="json", by_alias=True)
    )
    if options != RunOptions():
        await deps.object_store.put_json(
            run_options_key(ctx.workspace_id, run_id),
            options.model_dump(mode="json", exclude_defaults=True),
        )
    # The trigger payload rides its own key, not the run's `input_ref` (which a
    # draft run already spends on the definition snapshot). The engine reads it
    # by key for any node whose manifest kind is "trigger", so this is the same
    # injection path `/v1 …/run` and the webhook ingress use.
    if body is not None and body.input is not None:
        await deps.object_store.put_json(
            trigger_input_key(ctx.workspace_id, run_id), {"main": [{"json": body.input}]}
        )
    elif body is not None and body.case_id is not None:
        fixture = await _case_fixture(deps, ctx, flow_id, body.case_id, definition)
        if fixture.trigger is not None:
            await deps.object_store.put_json(
                trigger_input_key(ctx.workspace_id, run_id), {"main": fixture.trigger.items}
            )
    replaying = options.source_run_id is not None and options.resolved_scope != "flow"
    async with _tx(deps, ctx.workspace_id) as conn:
        # P9.7: 429 in the INSERT's own transaction (advisory-lock exact).
        await check_concurrency(conn, ctx.workspace_id)
        # R6 (decision D-R6a): a draft test run executes, so it is a trigger
        # and is audited like every other admission (it was not before).
        await admit_run(
            conn,
            NewRun(
                id=run_id,
                workspace_id=ctx.workspace_id,
                flow_id=flow_id,
                flow_version=0,
                trigger_type="api",
                input_ref=snapshot_key,
                replay_of_run_id=options.source_run_id if replaying else None,
                replay_scope=options.resolved_scope if replaying else None,
                replay_step=start_node_id if replaying else None,
            ),
            audit=RunAudit(ctx=ctx, metadata={"surface": "studio", "draft": True}),
        )

    await start_run(
        deps.temporal,
        PipelineWorkflow.run,
        RunInput(
            run_id=run_id,
            flow_id=flow_id,
            flow_version=0,
            workspace_id=ctx.workspace_id,
            simulate=body.simulate if body is not None else False,
        ),
        run_id=run_id,
        task_queue=str(flow.task_queue),
    )

    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_run(conn, ctx.workspace_id, run_id)
    return StudioTestRunOut(**_studio_run_out(row).model_dump(), plan=steps)


# -- Step Workbench 3.1: live expression preview -------------------------------


@studio_flows_router.post("/flows/{flow_id}/nodes/{node_id}/preview")
async def preview_expressions(
    flow_id: str, node_id: str, body: PreviewIn, ctx: WorkspaceDep, deps: DepsDep
) -> PreviewOut:
    """What each of a step's fields resolves to against one input item (G4),
    by the engine's evaluator over the same scope Run Code uses: the open
    run's outputs, else pins, else nothing. Reads only; runs nothing."""
    node_items, sample, variables = await _code_run_scope(
        deps, ctx.workspace_id, flow_id, node_id, body.sample_items, body.run_id
    )
    index = min(max(body.item, 0), max(len(sample) - 1, 0))
    chosen = sample[index] if sample else {"json": {}}
    scope = build_editor_scope(sample_items=[chosen], node_items=node_items, variables=variables)
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    node_type = next(
        (
            n.get("type")
            for n in (flow.draft_definition or {}).get("nodes", [])
            if isinstance(n, dict) and n.get("id") == node_id
        ),
        None,
    )
    from tamtree_server.declarative_extensions import resolve_node_manifests

    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=ctx.workspace_id, engine=deps.db
    )
    return PreviewOut(
        fields=preview_fields(
            body.fields,
            scope=scope,
            item_json=preview_item_json(chosen),
            manifest=manifests.get(str(node_type)) if node_type else None,
        ),
        item=index,
        items=len(sample),
    )


# -- Step Workbench 1.6: ephemeral Test step -----------------------------------


_STEP_TEST_TIMEOUT = timedelta(minutes=6)


async def _test_step_trigger_items(
    deps: Any,
    workspace_id: str,
    definition: FlowDefinition,
    manifests: Mapping[str, Any],
    node_id: str,
    case_fixture: Any,
    source_run_id: str | None,
) -> list[dict[str, Any]] | None:
    """What the trigger hands on in a Test step, in the order a run's planner
    trusts a step it does not run: the case's payload, then the trigger's pin,
    then the source run's recorded output. Testing the trigger itself used to
    get none of these (only a case payload was staged), so a pinned trigger
    emitted one empty item."""
    if case_fixture is not None and case_fixture.trigger is not None:
        return list(case_fixture.trigger.items)
    node = next((n for n in definition.nodes if n.id == node_id), None)
    manifest = manifests.get(node.type) if node is not None else None
    if manifest is None or manifest.kind != "trigger":
        return None
    pin = definition.pinned_data.get(node_id)
    if pin:
        return [item.model_dump(mode="json", by_alias=True) for item in pin]
    if source_run_id is not None:
        recorded = await deps.object_store.get_json(
            step_output_key(workspace_id, source_run_id, node_id)
        )
        if isinstance(recorded, dict) and recorded.get("main"):
            return list(recorded["main"])
    return None


@studio_flows_router.post("/flows/{flow_id}/nodes/{node_id}/test-step")
async def test_step(
    flow_id: str,
    node_id: str,
    body: StepTestIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> StepTestOut:
    """Test one step of the draft as edited and answer in the request (D11).

    Not a run: no run row, nothing in the runs panel; the bench keeps the
    attempt. The step runs on the worker through the pipeline's own step
    machinery (`StepTestWorkflow`), after any upstream step with no known
    output, under the same side-effect guard a test run has: `dry_run` (the
    default) builds every side-effecting request and skips the call; `live`
    sends this step for real. Its spend goes on the usage ledger, and the
    handler audits `step.test` naming the steps that ran live."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        raw = body.definition if body.definition is not None else flow.draft_definition
        if not raw:
            raise ApiError(409, "conflict", f"flow {flow_id} has no draft definition")
        definition = FlowDefinition.model_validate(raw)
        if definition.flow_type == "crew":
            raise ApiError(409, "conflict", "crew flows run through conversations")
        await _check_skill_attachments(conn, definition, deps.registry)
    node = next((n for n in definition.nodes if n.id == node_id), None)
    if node is None:
        raise ApiError(404, "not_found", f"step {node_id!r} is not in this workflow")
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}

    if body.mode == "pinned":
        # Use pinned output: nothing runs, and nothing is spent.
        pin = definition.pinned_data.get(node_id)
        if not pin:
            raise ApiError(422, "validation_error", f"step {node_id!r} has no pinned output")
        doc = pin_output_doc(node.type, [i.model_dump(mode="json", by_alias=True) for i in pin])
        return StepTestOut(node_id=node_id, status="succeeded", ports=doc, pinned=True)
    if node.type in EPHEMERAL_ROLES:
        return StepTestOut(
            node_id=node_id,
            status="needs_run",
            error="This step waits or starts other runs, so it is tested in a real run.",
        )

    await validate_definition_for_workspace(
        definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
    )
    await check_compute_entitlements(deps.db, ctx, registry=deps.registry, definition=definition)
    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # P4.9: 402 before executing
    await _check_code_run_rate(request, ctx.workspace_id)  # TI-6: the Run Code cap
    # 4.1/4.2: a test case as the Test with source — its mocks stand in for
    # their steps, its trigger items are the run's input, its variables and
    # live list apply.
    case_fixture = (
        await _case_fixture(deps, ctx, flow_id, body.source.case_id, definition)
        if body.source is not None and body.source.case_id is not None
        else None
    )
    if case_fixture is not None:
        definition = _case_owns_trigger(definition, manifests)

    live = [
        *body.live,
        *(case_fixture.live if case_fixture is not None else []),
        *([node_id] if body.mode == "live" else []),
    ]
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            options, plan = await resolve_run_options(
                conn,
                deps.object_store,
                definition,
                manifests,
                flow_id=flow_id,
                workspace_id=ctx.workspace_id,
                start_node_id=node_id,
                scope="step",
                source_run_id=body.source.run_id if body.source is not None else None,
                mocks=_fixture_mocks(case_fixture, node_id) if case_fixture is not None else None,
                variables=case_fixture.variables if case_fixture is not None else None,
                overrides=_fixture_overrides(case_fixture) if case_fixture is not None else None,
                live=live,
                dry_run=True,
            )
        except RunPlanError as error:
            raise ApiError(error.status, error.code, str(error)) from error
        if body.inputs is not None:
            # Inline inputs are the step's input: nothing upstream runs.
            plan = ScopedPlan(
                executes=frozenset({node_id}),
                sources={
                    nid: ("run" if nid == node_id else how if how != "run" else "skipped")
                    for nid, how in plan.sources.items()
                },
            )
        await _refuse_unpublished_children(
            conn, definition, start_node_id=node_id, executes=set(plan.executes)
        )
    steps_out = plan_steps(
        definition,
        manifests,
        plan,
        source_run_id=options.source_run_id,
        guarded=True,
        live=options.live,
        describe_target=_target_describer(deps.registry),
    )
    order = [nid for nid in definition.nodes_in_order if nid in plan.executes and nid != node_id]
    test_id = str(uuid7())
    inputs_ref = await stage_step_test(
        deps.object_store,
        workspace_id=ctx.workspace_id,
        test_id=test_id,
        definition=definition,
        options=options,
        plan=plan,
        inputs=body.inputs,
    )
    trigger_items = await _test_step_trigger_items(
        deps, ctx.workspace_id, definition, manifests, node_id, case_fixture, options.source_run_id
    )
    if trigger_items is not None:
        await deps.object_store.put_json(
            trigger_input_key(ctx.workspace_id, test_id), {"main": trigger_items}
        )
    outcome: StepTestOutcome = await deps.temporal.execute_workflow(
        StepTestWorkflow.run,
        StepTestRun(
            run=RunInput(
                run_id=test_id, flow_id=flow_id, flow_version=0, workspace_id=ctx.workspace_id
            ),
            steps=[*order, node_id],
            inputs_ref=inputs_ref,
            item_index=body.item,
            variables={
                **{spec.name: spec.default for spec in definition.variables},
                **options.variables,
            },
        ),
        id=f"step-test-{test_id}",
        task_queue=str(flow.task_queue),
        execution_timeout=_STEP_TEST_TIMEOUT,
    )

    # The spend is real even though nothing is a run: one ledger row per step
    # that called a model, keyed by the test so a redelivery never doubles it.
    for result in outcome.results:
        if result.tokens_in or result.tokens_out or result.cost_source is not None:
            await record_usage(
                deps.db,
                workspace_id=ctx.workspace_id,
                node_id=node_id_for(NS_STEP_TEST, test_id, result.node_id),
                provider=result.provider,
                model=result.model,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cost_usd=result.cost_usd if result.cost_source == "billed" else None,
            )
    ran_live = [
        step.node_id
        for step in steps_out
        if step.mode == "live" and any(r.node_id == step.node_id for r in outcome.results)
    ]
    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            action="step.test",
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
            metadata={"mode": body.mode, "live_steps": ran_live, "test_id": test_id},
        )

    target = next((r for r in outcome.results if r.node_id == node_id), None)
    # What every earlier step handed on in this test, ran or staged, so the
    # bench's Input pane shows the whole flow's data after one Test step.
    produced = {r.node_id: r.output_ref for r in outcome.results if r.output_ref}
    upstream_outputs: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for ancestor in ancestor_ids(definition, node_id):
        handed_on = await deps.object_store.get_json(
            produced.get(ancestor) or step_output_key(ctx.workspace_id, test_id, ancestor)
        )
        if isinstance(handed_on, dict):
            upstream_outputs[ancestor] = handed_on
    upstream = [
        StepTestStepOut(
            node_id=r.node_id,
            status=r.status,
            duration_ms=r.duration_ms,
            error=r.error,
            dry_run=bool(r.sent and r.sent.get("dry_run")),
        )
        for r in outcome.results
        if r.node_id != node_id
    ]
    if target is None:
        failed = next((r for r in outcome.results if r.status != "succeeded"), None)
        return StepTestOut(
            node_id=node_id,
            status="failed",
            error=(
                f"Step {failed.node_id!r}, which runs first, failed: {failed.error}"
                if failed is not None
                else "The step did not run."
            ),
            upstream=upstream,
            upstream_outputs=upstream_outputs,
            plan=steps_out,
        )
    ports: dict[str, list[dict[str, Any]]] = {}
    if target.output_ref:
        stored = await deps.object_store.get_json(target.output_ref)
        if isinstance(stored, dict):
            ports = stored
    return StepTestOut(
        node_id=node_id,
        status=target.status,
        ports=ports,
        logs=target.logs,
        sent=target.sent,
        dry_run=bool(target.sent and target.sent.get("dry_run")),
        duration_ms=target.duration_ms,
        tokens_in=target.tokens_in,
        tokens_out=target.tokens_out,
        cost_usd=float(target.cost_usd) if target.cost_usd is not None else None,
        cost_source=target.cost_source,
        error=target.error,
        error_field=target.error_field,
        upstream=upstream,
        upstream_outputs=upstream_outputs,
        plan=steps_out,
    )


# -- in-editor Run Code (CN3 / T1.4) -------------------------------------------


async def _studio_tool_runtime(request: Request, deps: V1Deps) -> Any:
    """The composite ToolRuntime — the *same* wiring the worker and the tools
    Inspector use (I3: one execution path). Built once per process, cached on
    app state alongside the tools-API cache so a Run Code test can never drift
    onto a weaker sandbox than a real run."""
    runtime = getattr(request.app.state, "tool_runtime", None)
    if runtime is not None:
        return runtime
    if deps.crypto is None:
        raise ApiError(503, "unavailable", "Running code is not available here")
    from tamtree_server.tool_runtime_wiring import build_tool_runtime

    runtime = build_tool_runtime(db_engine=deps.db, registry=deps.registry, crypto=deps.crypto)
    request.app.state.tool_runtime = runtime
    return runtime


async def _check_code_run_rate(
    request: Request, workspace_id: str, *, bucket: str = "coderun"
) -> None:
    """TI-6 noisy-neighbour: a per-workspace requests/minute cap on Run Code,
    reusing the P9.7 limiter. Fails open (the limiter itself fails open on a
    Redis outage — availability over strictness). `bucket` keeps another
    author-pressed request (D1b's sample fetch) under the same rate without
    spending Run Code's."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    rpm = Settings().code_run_rate_per_min
    if limiter is None or rpm <= 0:
        return
    limits = KeyLimits(key_ref=f"{bucket}:{workspace_id}", rate_limit_rpm=rpm)
    try:
        await limiter.acquire(limits)  # no concurrency permit → nothing to release
    except RateLimited as error:
        detail = {"retry_after_s": error.retry_after_s} if error.retry_after_s is not None else None
        raise ApiError(429, error.code, error.message, detail=detail) from error


async def _run_node_outputs(
    deps: V1Deps, workspace_id: str, flow_id: str, run_id: str | None
) -> dict[str, dict[str, Any]]:
    """One run's stored step outputs, `node_id -> {port: [raw item, …]}`.

    The same documents `_load_node_items` (`activities/pipeline.py`) reads to
    build a real run's `$node()` scope, fetched the way every other editor read
    of a step output does it: the ref out of `run_steps` inside the transaction,
    the document out of the object store outside it.

    Workspace- and flow-scoped in the query itself, so a `run_id` belonging to
    another workspace, or to another flow (authz A6: the route gate checked
    only the flow), selects nothing and resolves like a run that does not
    exist. No
    new reachability either way: these are the outputs the editor's own run
    viewer already renders for this run.
    """
    if not run_id or deps.object_store is None:
        return {}
    async with _tx(deps, workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT node_id, output_ref FROM run_steps"
                    " WHERE workspace_id = :ws AND run_id = :run"
                    " AND run_id IN (SELECT id FROM runs WHERE id = :run AND flow_id = :flow)"
                    " AND output_ref IS NOT NULL"
                ),
                {"ws": workspace_id, "run": run_id, "flow": flow_id},
            )
        ).fetchall()
    docs: dict[str, dict[str, Any]] = {}
    for row in rows:
        stored = await deps.object_store.get_json(str(row.output_ref))
        if isinstance(stored, dict):
            docs[str(row.node_id)] = stored
    return docs


async def _code_run_scope(
    deps: V1Deps,
    workspace_id: str,
    flow_id: str,
    node_id: str,
    override: list[dict[str, Any]] | None,
    run_id: str | None = None,
) -> tuple[dict[str, dict[str, list[Item]]], list[dict[str, Any]], dict[str, Any]]:
    """Assemble the editor's sample scope from the draft's pinned data (P3.4):
    `node_items` (id → port → items, for `{{ }}` upstream refs), the sample fed to
    the code — the caller's `sample_items`, else the node's pinned upstream
    output, else a single empty item — and §6.7's `$vars` as the flow declares
    them (P1), which is what the first step of a real run would see.

    **Every node the flow declares, not only the pinned ones.** This used to
    iterate `pinned_data`, so a step with no pin was not in the scope at all and
    `$node("if_1", "true")` came back as `unknown node 'if_1'` — a typo's error
    for a reference the picker itself had just written and a run resolves fine.
    (The port half of that was fixed first, in `2fb7b6b0`; the node half is
    this, and until it landed the gap had only moved up a level and changed its
    wording.) Now every node in the definition is seeded with every port its
    manifest declares, which is what `_load_node_items` does for a run, so the
    editor and the run agree about what counts as a typo: a declared port that
    received nothing resolves to `[]`, a step that is not in the flow is still
    an error. A pin left behind by a deleted step is dropped rather than
    resolved, for the same reason — the run cannot see it either.

    **Three sources for a node's items, in order.** The open run's stored
    output for that step, then its pinned data, then nothing:

    * **The run** (`run_id`) is the answer whenever the editor has one loaded.
      Testing a step against anything but the run on screen is a surprise every
      time — "I ran the flow, I can see the 3 and the 2, the Code step cannot"
      was the reported failure, and it was exactly true: the endpoint took no
      run id at all. These are read per port, as the run wrote them, so a
      branch here holds what that branch actually routed.
    * **A pin** stands in for a step the run did not reach. `pinned_data` is
      stored per *node* and cannot say which branch its items came out of, so
      its items are seeded under **every** port the manifest declares. An
      approximation, and an honest one: an If *routes* items rather than
      reshaping them, so every branch carries the same fields and only the split
      between them is missing — precisely what a pin does not record.
    * **Neither** leaves the declared ports empty, which reads as "this step has
      not produced anything", not as "no such step".

    Seeding a declared port empty is worse than seeding it wrong only when the
    alternative is silence; it is better than an error that reads like a typo on
    a reference that is correct."""
    async with _tx(deps, workspace_id) as conn:
        flow = await _fetch_flow(conn, workspace_id, flow_id)
    node_items: dict[str, dict[str, list[Item]]] = {}
    upstream_sample: list[dict[str, Any]] = []
    definition: FlowDefinition | None = None
    if flow.draft_definition:
        with contextlib.suppress(Exception):
            definition = FlowDefinition.model_validate(flow.draft_definition)
    pinned = (definition.pinned_data if definition else None) or {}
    from tamtree_server.declarative_extensions import resolve_node_manifests

    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=workspace_id, engine=deps.db
    )
    run_docs = await _run_node_outputs(deps, workspace_id, flow_id, run_id)
    for node in definition.nodes if definition else []:
        # The step under test has no output of its own yet, in a run or here.
        if node.id == node_id:
            continue
        manifest = manifests.get(node.type)
        # A node whose manifest is not resolvable — an uninstalled plugin, a
        # step from an extension that failed to load — falls back to `main`,
        # which is what `$node("x")` has always meant and what this built before.
        ports = [port.name for port in manifest.outputs] if manifest else []
        seeded: dict[str, list[Item]] = {port: [] for port in (ports or ["main"])}
        doc = run_docs.get(node.id)
        if doc is not None:
            # Per port, as the run wrote them: a branch holds what it routed.
            for port_name, raw_items in doc.items():
                if isinstance(raw_items, list):
                    seeded[port_name] = [Item.model_validate(raw) for raw in raw_items]
        elif pinned.get(node.id):
            seeded = {port: list(pinned[node.id]) for port in seeded}
        node_items[node.id] = seeded
    if definition is not None:
        upstream = [
            (c.from_node, c.from_port) for c in definition.connections if c.to_node == node_id
        ]
        for up, from_port in upstream:
            # Run before pin, the same order the scope above uses, so the items
            # the code is handed and the items `$node("up")` resolves to cannot
            # come from two different places. Read from the port that actually
            # feeds this step: a Code node wired to an If's `true` branch tests
            # against what went down `true`, not down `false`.
            doc = run_docs.get(up) or {}
            routed = doc.get(from_port or "main")
            if isinstance(routed, list) and routed:
                upstream_sample = [item for item in routed if isinstance(item, dict)]
                break
            if pinned.get(up):
                upstream_sample = [it.model_dump(mode="json", by_alias=True) for it in pinned[up]]
                break
    sample = override if override is not None else (upstream_sample or [{"json": {}}])
    return node_items, sample, variable_defaults(definition)


class PackageOut(BaseModel):
    """One declared package and what it resolved to (CN6)."""

    name: str
    version: str | None = None
    resolved_version: str | None = None


class PackageSetOut(BaseModel):
    """A Code node's package set and where its resolution got to.

    `status` drives the editor's chip: still working, ready, or failed with a
    reason the author can act on."""

    node_id: str
    language: str
    status: Literal["resolving", "ready", "failed"]
    error: str | None = None
    packages: list[PackageOut] = []


class PackageSetPage(BaseModel):
    items: list[PackageSetOut] = []


@studio_flows_router.get("/flows/{flow_id}/packages")
async def flow_packages(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> PackageSetPage:
    """Package-set status for every Code node in the flow's draft (CN6/T3.3).

    Polled by the editor while a set resolves. Reads the *draft*, so what the
    panel shows is what the author is editing rather than what was last
    published."""
    from tamtree_server.code_packages import node_package_sets

    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        definition = row.draft_definition
        if not definition:
            return PackageSetPage()
        try:
            refs = node_package_sets(FlowDefinition.model_validate(definition))
        except ValueError:
            # An invalid declaration can't have a set; the save path is what
            # reports why, not this status read.
            return PackageSetPage()
        if not refs:
            return PackageSetPage()
        rows = (
            await conn.execute(
                text(
                    "SELECT set_hash, language, status, error, resolved"
                    " FROM code_package_sets WHERE set_hash = ANY(:hashes)"
                ),
                {"hashes": [ref.hash for ref in refs]},
            )
        ).all()

    by_key = {(str(r.language), str(r.set_hash)): r for r in rows}
    items: list[PackageSetOut] = []
    for ref in refs:
        found = by_key.get((ref.language, ref.hash))
        resolved = {
            str(entry.get("name")): str(entry.get("version"))
            for entry in (list(found.resolved or []) if found is not None else [])
        }
        raw_status = str(found.status) if found is not None else "resolving"
        # A row we haven't seen means the save that creates it hasn't landed
        # yet — "resolving" is the honest state, not an error.
        status: Literal["resolving", "ready", "failed"] = "resolving"
        if raw_status == "ready":
            status = "ready"
        elif raw_status == "failed":
            status = "failed"
        items.append(
            PackageSetOut(
                node_id=ref.node_id,
                language=ref.language,
                status=status,
                error=str(found.error) if found is not None and found.error else None,
                packages=[
                    PackageOut(
                        name=spec.name,
                        version=spec.version,
                        resolved_version=resolved.get(spec.name),
                    )
                    for spec in ref.specs
                ],
            )
        )
    return PackageSetPage(items=items)


#: How far back a step's last output is looked for. `run_steps` is partitioned by
#: `created_at`, so an unbounded scan reads every partition on a route the editor
#: calls on every node select; a month is well past the point where "the shape it
#: produced last time" is the shape anyone is still mapping against.
_OBSERVED_WINDOW_DAYS = 30


async def _last_step_output(
    conn: AsyncConnection,
    workspace_id: str,
    flow_id: str,
    node_id: str,
    run_id: str | None,
) -> tuple[str, str] | None:
    """`(run_id, output_ref)` of the most recent run that produced output for
    this node — the observed provenance's source. `None` when it has never run
    inside the window, which is the normal state of a flow being built."""
    if run_id:
        row = (
            await conn.execute(
                text(
                    "SELECT run_id, output_ref FROM run_steps"
                    " WHERE workspace_id = :ws AND run_id = :run AND node_id = :node"
                    " AND run_id IN (SELECT id FROM runs WHERE id = :run AND flow_id = :flow)"
                    " AND output_ref IS NOT NULL"
                    " ORDER BY created_at DESC LIMIT 1"
                ),
                {"ws": workspace_id, "run": run_id, "node": node_id, "flow": flow_id},
            )
        ).first()
    else:
        row = (
            await conn.execute(
                text(
                    "SELECT s.run_id, s.output_ref FROM run_steps s"
                    " JOIN runs r ON r.id = s.run_id AND r.workspace_id = s.workspace_id"
                    " WHERE s.workspace_id = :ws AND r.flow_id = :flow AND s.node_id = :node"
                    " AND s.output_ref IS NOT NULL AND s.created_at >= :floor"
                    " ORDER BY s.created_at DESC LIMIT 1"
                ),
                {
                    "ws": workspace_id,
                    "flow": flow_id,
                    "node": node_id,
                    "floor": datetime.now(UTC) - timedelta(days=_OBSERVED_WINDOW_DAYS),
                },
            )
        ).first()
    if row is None or not row.output_ref:
        return None
    return str(row.run_id), str(row.output_ref)


async def _trigger_sample(
    conn: AsyncConnection, flow_id: str, node_id: str
) -> dict[str, Any] | None:
    """A trigger's last *real* fire, as a port payload (P12.2 TR10e).

    A trigger is the one step a test run tells you nothing about — it is handed
    an empty item — so without this the first step of a flow has a contract
    built from a payload nobody ever sent. `trigger_state.last_sample` is the
    real delivery, stored as `{item: {...}}`; an oversized one is stored as a
    `{truncated: true, bytes: n}` marker instead, which describes the storage
    rather than the payload and is skipped for the reason `fieldsFromSample`
    skips it — offering `truncated` and `bytes` as fields is worse than
    offering none.
    """
    row = (
        await conn.execute(
            text(
                "SELECT ts.last_sample FROM triggers t"
                " JOIN trigger_state ts ON ts.trigger_id = t.id"
                " WHERE t.flow_id = :flow AND t.config->>'node_id' = :node"
                " AND ts.last_sample IS NOT NULL LIMIT 1"
            ),
            {"flow": flow_id, "node": node_id},
        )
    ).first()
    sample = row.last_sample if row is not None else None
    if not isinstance(sample, dict) or not isinstance(sample.get("item"), dict):
        return None
    return {"main": [{"json": sample["item"]}]}


@studio_flows_router.get("/flows/{flow_id}/steps/{node_id}/contract")
async def step_contract(
    flow_id: str,
    node_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    port: str = Query("main", description="Which output port to describe"),
    run_id: str | None = Query(None, description="Read samples from this run, not the latest"),
) -> StepContractOut:
    """T3.3: what this step emits — one contract merged from every provenance
    there is (`step_contract.py` holds the precedence and the reasoning).

    Read against the **draft**, like every other editor read here: the shape
    being mapped is the one the author is editing, not the one last published.

    Degrades rather than fails. A node with no declaration, no author-typed
    schema and no run yields an empty contract, which is honestly "nothing is
    known about this step yet" — the state the editor was permanently in before
    this route existed."""
    from tamtree_server.declarative_extensions import resolve_node_manifests

    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        definition: FlowDefinition | None = None
        if flow.draft_definition:
            # A draft that no longer parses is a draft mid-edit; the save path
            # is what reports why, not a read the panel makes on every click.
            with contextlib.suppress(Exception):
                definition = FlowDefinition.model_validate(flow.draft_definition)
        node = next((n for n in (definition.nodes if definition else []) if n.id == node_id), None)
        if definition is not None and node is None:
            raise ApiError(404, "not_found", f"flow {flow_id} has no step {node_id}")
        found = await _last_step_output(conn, ctx.workspace_id, flow_id, node_id, run_id)
        # Only when no run answered: a real delivery describes the trigger, but
        # a run this author just watched describes what they are working on.
        fired = (
            await _trigger_sample(conn, flow_id, node_id)
            if found is None and run_id is None
            else None
        )

    # Object-store read outside the transaction, as the output drawer's does.
    payload: dict[str, Any] | None = fired
    observed_run_id: str | None = None
    if found is not None and deps.object_store is not None:
        observed_run_id, output_ref = found
        stored = await deps.object_store.get_json(output_ref)
        if isinstance(stored, dict):
            payload = stored
    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=ctx.workspace_id, engine=deps.db
    )
    items, sample_source = observed_items(
        definition, node_id, payload, port, "trigger" if fired is not None else "run"
    )
    return resolve_step_contract(
        node_id=node_id,
        port=port,
        node=node,
        manifest=manifests.get(node.type) if node is not None else None,
        items=items,
        sample_source=sample_source,
        run_id=observed_run_id,
    )


class WebhookCaptureOut(BaseModel):
    """T3.7: the state of one step's "listen for a test event" window."""

    #: False when nothing is armed — the resting state, and not an error.
    armed: bool
    #: Where a sender should post. `None` once nothing is armed.
    url: str | None = None
    expires_at: str | None = None
    #: True once the window has closed with nothing caught — a different
    #: sentence from "not armed", and the one the author needs.
    expired: bool = False
    captured_at: str | None = None
    #: The delivery, as JSON. `None` until one arrives.
    payload: Any | None = None


def _capture_out(row: dict[str, Any] | None, public_url: str) -> WebhookCaptureOut:
    if row is None:
        return WebhookCaptureOut(armed=False)
    expires_at = row["expires_at"]
    captured_at = row["captured_at"]
    expired = captured_at is None and expires_at is not None and expires_at <= datetime.now(UTC)
    return WebhookCaptureOut(
        armed=True,
        url=capture_url(public_url, str(row["token"])),
        expires_at=expires_at.isoformat() if expires_at else None,
        expired=expired,
        captured_at=captured_at.isoformat() if captured_at else None,
        payload=row["payload"],
    )


@studio_flows_router.post("/flows/{flow_id}/steps/{node_id}/webhook-capture")
async def arm_webhook_capture(
    flow_id: str, node_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> WebhookCaptureOut:
    """T3.7: start listening for one test delivery, on a disposable URL.

    Editor-only and draft-only by design — the whole point is to describe a
    payload *before* the flow is published. Nothing here registers a webhook,
    and a delivery to this URL never starts a run
    (`webhook_capture.py` carries the reasoning and the two product calls).

    Editor role is enforced centrally by `enforce_studio_authz` via the route's
    `ROUTE_TABLE` entry, like every other write here."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        row = await arm_capture(
            conn, workspace_id=ctx.workspace_id, flow_id=flow_id, node_id=node_id
        )
    return _capture_out(row, Settings().webhook_url())


@studio_flows_router.get("/flows/{flow_id}/steps/{node_id}/webhook-capture")
async def get_webhook_capture(
    flow_id: str, node_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> WebhookCaptureOut:
    """T3.7: has anything arrived yet? Polled by the editor while a window is
    open; answers `armed: false` for a step that never armed one, which is the
    resting state rather than a 404."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        row = await read_capture(
            conn, workspace_id=ctx.workspace_id, flow_id=flow_id, node_id=node_id
        )
    return _capture_out(row, Settings().webhook_url())


@studio_flows_router.delete("/flows/{flow_id}/steps/{node_id}/webhook-capture", status_code=204)
async def stop_webhook_capture(
    flow_id: str, node_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> Response:
    """T3.7: stop listening, and drop what was caught. Deleting the payload is
    the point, not a side effect — a webhook body is usually somebody's real
    data, and "I'm done with this" has to mean it is gone."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        await release_capture(conn, workspace_id=ctx.workspace_id, flow_id=flow_id, node_id=node_id)
    return Response(status_code=204)


@studio_flows_router.post("/flows/{flow_id}/nodes/{node_id}/test-code")
async def test_code(
    flow_id: str,
    node_id: str,
    body: CodeTestIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> CodeTestOut:
    """CN3 Run Code: execute one Code node's code against sample input through
    the shared runtime (I3), behind the same authz + budget + rate gates as
    `test-run`. Editor tooling only — no run row, no Temporal, no idempotency
    ledger (code tools are not side-effecting) — but SEC-H1 audited (`code.test`).

    Code execution is built in: this runs in the app's own sandbox on every
    deployment profile, the same driver a published Code step uses (I3), and
    never in the App Runtime.

    Editor role is enforced centrally by `enforce_studio_authz` via the route's
    `ROUTE_TABLE` entry (viewers get a 403 before the handler runs)."""
    if body.language not in ("python", "javascript"):
        raise ApiError(422, "validation_error", f"unknown language {body.language!r}")

    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # P4.9: 402 before executing
    await _check_code_run_rate(request, ctx.workspace_id)  # TI-6: 429 at the cap

    node_items, sample_items, variables = await _code_run_scope(
        deps, ctx.workspace_id, flow_id, node_id, body.sample_items, body.run_id
    )
    try:
        inputs = resolve_inputs(
            body.input_data,
            sample_items=sample_items,
            node_items=node_items,
            variables=variables,
        )
    except ValueError as error:  # bad expression / row — plain-language, no leak
        message = sanitize_error(str(error))
        # `logs` stays **absent**, and that is the signal, not an oversight: the
        # sandbox was never created, so there is nothing that could have been
        # printed. The executed paths below always send a list (empty when the
        # code printed nothing), which lets the pane tell "ran and printed
        # nothing" from "never ran" and stop answering the second with "add
        # print() to your code" — advice an author whose print is on line 1 can
        # only read as the product not listening.
        return CodeTestOut(ok=False, error=message, detail=message, variables=variables)

    runtime = await _studio_tool_runtime(request, deps)
    # Same helpers the node uses, so the editor and a real run resolve an egress
    # level identically (I3 applied to configuration, not just execution).
    from tamtree_nodes.code import build_hosts, resolve_network_level

    from tamtree_server.code_egress import PolicyViolation, check_egress, load_policy

    try:
        network = resolve_network_level(body.network, body.allow_network)
        hosts = build_hosts(body.network_hosts)
    except ValueError as error:
        raise ApiError(422, "validation_error", str(error)) from error
    # The same workspace bound flow-save enforces (D-CN8). Without it, Run Code
    # would be a way to exercise egress the workspace forbids on a saved flow.
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            check_egress(await load_policy(conn), network, hosts)
        except PolicyViolation as error:
            raise ApiError(422, "validation_error", str(error)) from error
    limits = ToolLimits(
        timeout_s=min(int(body.timeout_s or 30), 30),
        network=network,
        egress_allowlist=hosts,
    )
    result = await runtime.execute(
        ToolSpec(id=f"code:{node_id}", kind="code"),
        {
            "language": body.language,
            "code": body.code,
            "items": sample_items,
            "inputs": inputs,
            # The same `variables` the Inputs rows above resolved against,
            # so `variables['x']` in the code and `{{ $vars['x'] }}` in a row
            # cannot answer differently in the one surface built to compare
            # them. `_code_run_scope` already computed it from the flow's
            # declared defaults (architect §5.3).
            "variables": variables,
        },
        workspace_id=ctx.workspace_id,
        idempotency_key=None,
        limits=limits,
    )

    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            action="code.test",
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
        )

    if not result.ok:
        message = sanitize_error(result.error or "code failed")
        failed_logs = (result.output or {}).get("logs", []) or []
        reported_line = (result.output or {}).get("error_line")
        return CodeTestOut(
            ok=False,
            error=message,
            detail=message,
            error_line=reported_line if isinstance(reported_line, int) else None,
            # Whatever the code printed before it failed. The runtime recovers
            # these from the launcher's stderr; this branch used to send none at
            # all, so the Logs pane offered "Nothing logged. Add print() to your
            # code" to an author whose prints had run and been discarded — the
            # one instruction guaranteed not to help. Same MC-8 treatment as the
            # success path: control-stripped before it reaches the browser.
            logs=[strip_control(str(line)) for line in failed_logs],
            duration_ms=result.duration_ms,
            variables=variables,
            # §G2: reported on a failure too. "What did `inputs['x']` actually
            # hold" is the first question a KeyError asks, and the row that fed
            # it is on screen next to the error.
            inputs=inputs,
        )
    output = result.output or {}
    raw_logs = output.get("logs", []) or []
    return CodeTestOut(
        ok=True,
        items=output.get("items", []),
        logs=[strip_control(str(line)) for line in raw_logs],  # MC-8 before render
        duration_ms=result.duration_ms,
        # Reported on every outcome, failures included: "which starting values
        # did this run against" is asked hardest when the code did not work.
        variables=variables,
        # §G2: the Inputs rows as resolved, so the card can print the value
        # between a row's `{{ }}` and the `inputs['name']` its code reads.
        inputs=inputs,
    )


async def _check_code_gen_rate(request: Request, workspace_id: str) -> None:
    """TI-6, the codegen arm: a lower per-workspace cap than Run Code's, because
    each call spends provider money. Same limiter, same fail-open posture."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    rpm = Settings().code_gen_rate_per_min
    if limiter is None or rpm <= 0:
        return
    limits = KeyLimits(key_ref=f"codegen:{workspace_id}", rate_limit_rpm=rpm)
    try:
        await limiter.acquire(limits)
    except RateLimited as error:
        detail = {"retry_after_s": error.retry_after_s} if error.retry_after_s is not None else None
        raise ApiError(429, error.code, error.message, detail=detail) from error


async def _code_node_context(
    deps: V1Deps, workspace_id: str, flow_id: str, node_id: str
) -> tuple[list[str], list[str]]:
    """The node's Inputs row **names** and its declared package names, read
    from the draft. Names only — a row's value can hold live customer data
    pulled through `{{ }}`, and the author does not expect the editor to
    forward it to a model provider."""
    async with _tx(deps, workspace_id) as conn:
        flow = await _fetch_flow(conn, workspace_id, flow_id)
    if not flow.draft_definition:
        return [], []
    try:
        definition = FlowDefinition.model_validate(flow.draft_definition)
    except Exception:  # a malformed draft must not block generation
        return [], []
    node = next((n for n in definition.nodes if n.id == node_id), None)
    if node is None:
        return [], []
    names = [
        str(row.get("name"))
        for row in (node.params.get("input_data") or [])
        if isinstance(row, dict) and row.get("name")
    ]
    packages: list[str] = []
    for entry in node.params.get("packages") or []:
        if isinstance(entry, dict) and entry.get("name"):
            version = entry.get("version")
            packages.append(f"{entry['name']}=={version}" if version else str(entry["name"]))
    return names, packages


@studio_flows_router.post("/flows/{flow_id}/nodes/{node_id}/generate-code")
async def generate_code(
    flow_id: str,
    node_id: str,
    body: CodeGenIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> CodeGenOut:
    """CN7 codegen (D-CN6): one server-side model call that returns code for the
    author to preview. Gate order copies `test-code` — authz (centrally, via
    `ROUTE_TABLE`) → budget → rate limit → the call.

    This endpoint **never executes anything**. It returns text; T4.2/T4.3 show it
    as a diff the user applies by hand, and applying it is an ordinary param
    edit. That is what keeps MC-7 tolerable: prompt injection through upstream
    sample data can at worst produce code the user reads, discards, or runs in
    exactly the sandbox hand-written code runs in (ST-7).

    Not gated on the hosted profile: generation is a control-plane call, not code
    execution. The *result* still cannot be run there, because T2.3 refuses
    execution in the runtime."""
    if body.language not in ("python", "javascript"):
        raise ApiError(422, "validation_error", f"unknown language {body.language!r}")
    if body.mode not in ("write", "modify", "fix"):
        raise ApiError(422, "validation_error", f"unknown mode {body.mode!r}")
    if not body.prompt.strip():
        raise ApiError(422, "validation_error", "Describe what you want the step to do.")

    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # P4.9: 402 before spending
    await _check_code_gen_rate(request, ctx.workspace_id)  # TI-6: 429 at the cap

    if deps.crypto is None:
        raise ApiError(503, "unavailable", "AI generation isn't configured on this deployment.")
    from tamtree_server.modelresolver import PostgresModelResolver

    resolver = PostgresModelResolver(deps.db, deps.crypto)
    raw = await resolver.resolve_profile(ctx.workspace_id, body.model_profile)
    if raw is None:
        raise ApiError(
            422,
            "validation_error",
            "No model is set up for this workspace yet. Add one under Models first.",
        )

    input_names, packages = await _code_node_context(deps, ctx.workspace_id, flow_id, node_id)
    _, sample_items, _ = await _code_run_scope(deps, ctx.workspace_id, flow_id, node_id, None)
    # MC-7: sample values are redacted before they leave the deployment, and the
    # slot is dropped entirely when no PII detector is wired (fail closed).
    sample = await apply_redactor(
        redact_sample(sample_items),
        deps.registry.guardrails().get("pii"),
        ctx.workspace_id,
    )
    messages = build_messages(body, input_names=input_names, packages=packages, sample=sample)

    from tamtree_ai.models import ModelProfile, billed_cost_of_response, build_router

    profile = ModelProfile.model_validate(raw)
    try:
        # `cast`: LiteLLM types `messages` as a union of provider TypedDicts;
        # plain role/content dicts are what it actually accepts and what every
        # other call site here passes.
        response = await build_router([profile]).acompletion(
            model=profile.name, messages=cast(Any, messages)
        )
    except Exception as error:  # TI-7: a provider error must not carry its payload
        logger.warning("code.generate provider call failed", exc_info=True)
        raise ApiError(
            502, "upstream_error", "The model couldn't be reached. Try again in a moment."
        ) from error

    code, summary = parse_reply(str(response.choices[0].message.content or ""))
    raw_usage = getattr(response, "usage", None)
    usage = {
        "tokens_in": int(getattr(raw_usage, "prompt_tokens", 0) or 0),
        "tokens_out": int(getattr(raw_usage, "completion_tokens", 0) or 0),
    }
    # T3: these counts used to go only into the audit-log metadata below —
    # measured, recorded somewhere useless for cost, and never billed to
    # anyone. `code.generate` is authoring spend, so it ledgers with a NULL
    # `run_id` like knowledge ingest; the flow node is what makes the row
    # dedupe and what makes it explicable to a user reading their bill.
    await record_usage(
        deps.db,
        workspace_id=ctx.workspace_id,
        node_id=node_id_for(NS_CODEGEN, flow_id, node_id),
        provider=profile.provider,
        model=profile.model,
        tokens_in=usage["tokens_in"],
        tokens_out=usage["tokens_out"],
        # T3: the provider's own figure, off the same response the token counts
        # came from. Without it this row fell through to the estimated
        # `catalog` rung for spend the provider had already priced.
        cost_usd=billed_cost_of_response(response),
    )

    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            action="code.ai_generate",  # SEC-H1: who, which node, which mode, which profile
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
            metadata={
                "mode": body.mode,
                "language": body.language,
                "model_profile_id": raw.get("id"),
                **usage,
            },
        )

    return CodeGenOut(
        code=code,
        summary=sanitize_error(summary) if summary else "",
        model_profile_id=str(raw.get("id")) if raw.get("id") else None,
        usage=usage,
    )


# -- Step Workbench Phase 9: the agent on the bench ------------------------------


async def _bench_model_call(
    request: Request,
    ctx: WorkspaceContext,
    deps: V1Deps,
    *,
    flow_id: str,
    node_id: str,
    model_profile: str | None,
    input_sample: list[dict[str, Any]] | None,
    build: Any,
    action: str,
) -> tuple[str, Any, dict[str, int]]:
    """One bench model call (9.1/9.3), gated like code generation: authz
    (centrally) → budget → rate limit → redacted sample → the call → ledger →
    audit. Returns the reply text, the step's manifest and the usage."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    await _check_code_gen_rate(request, ctx.workspace_id)
    if deps.crypto is None:
        raise ApiError(503, "unavailable", "AI help isn't configured on this deployment.")
    node_type = next(
        (
            str(n.get("type"))
            for n in (flow.draft_definition or {}).get("nodes", [])
            if isinstance(n, dict) and n.get("id") == node_id
        ),
        None,
    )
    if node_type is None:
        raise ApiError(404, "not_found", f"step {node_id!r} is not in this workflow")
    from tamtree_server.declarative_extensions import resolve_node_manifests
    from tamtree_server.modelresolver import PostgresModelResolver

    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=ctx.workspace_id, engine=deps.db
    )
    manifest = manifests.get(node_type)
    raw = await PostgresModelResolver(deps.db, deps.crypto).resolve_profile(
        ctx.workspace_id, model_profile
    )
    if raw is None:
        raise ApiError(
            422,
            "validation_error",
            "No model is set up for this workspace yet. Add one under Models first.",
        )
    sample = await apply_redactor(
        redact_sample(input_sample), deps.registry.guardrails().get("pii"), ctx.workspace_id
    )
    messages = build(node_type=node_type, manifest=manifest, sample=sample)

    from tamtree_ai.models import ModelProfile, billed_cost_of_response, build_router

    profile = ModelProfile.model_validate(raw)
    try:
        response = await build_router([profile]).acompletion(
            model=profile.name, messages=cast(Any, messages)
        )
    except Exception as error:  # TI-7: a provider error must not carry its payload
        logger.warning("%s provider call failed", action, exc_info=True)
        raise ApiError(
            502, "upstream_error", "The model couldn't be reached. Try again in a moment."
        ) from error
    raw_usage = getattr(response, "usage", None)
    usage = {
        "tokens_in": int(getattr(raw_usage, "prompt_tokens", 0) or 0),
        "tokens_out": int(getattr(raw_usage, "completion_tokens", 0) or 0),
    }
    await record_usage(
        deps.db,
        workspace_id=ctx.workspace_id,
        node_id=node_id_for(NS_CODEGEN, flow_id, node_id, action),
        provider=profile.provider,
        model=profile.model,
        tokens_in=usage["tokens_in"],
        tokens_out=usage["tokens_out"],
        cost_usd=billed_cost_of_response(response),
    )
    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            action=action,
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
            metadata={"model_profile_id": raw.get("id"), **usage},
        )
    return str(response.choices[0].message.content or ""), manifest, usage


@studio_flows_router.post("/flows/{flow_id}/nodes/{node_id}/propose")
async def propose_step_change(
    flow_id: str,
    node_id: str,
    body: ProposeIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> ProposeOut:
    """9.1 "Make the output look like this": new params for the step. Runs
    nothing — the editor tests the proposal against the flow's cases before
    it shows it, and accepting it is an ordinary, undoable edit."""
    reply, manifest, usage = await _bench_model_call(
        request,
        ctx,
        deps,
        flow_id=flow_id,
        node_id=node_id,
        model_profile=body.model_profile,
        input_sample=body.input_sample,
        build=lambda **kwargs: propose_messages(body=body, **kwargs),
        action="step.ai_propose",
    )
    try:
        params, summary = parse_proposal(reply, manifest)
    except (ValueError, json.JSONDecodeError) as error:
        raise ApiError(502, "upstream_error", f"The proposal could not be used: {error}") from error
    return ProposeOut(
        params=params, summary=sanitize_error(summary) if summary else "", usage=usage
    )


@studio_flows_router.post("/flows/{flow_id}/nodes/{node_id}/explain")
async def explain_step(
    flow_id: str,
    node_id: str,
    body: ExplainIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> ExplainOut:
    """9.3 Explain this step, or its failure, from the attempt's input, what
    it sent and what came back."""
    reply, _, usage = await _bench_model_call(
        request,
        ctx,
        deps,
        flow_id=flow_id,
        node_id=node_id,
        model_profile=body.model_profile,
        input_sample=body.input_sample,
        build=lambda **kwargs: explain_messages(body=body, **kwargs),
        action="step.ai_explain",
    )
    return ExplainOut(explanation=strip_control(reply).strip(), usage=usage)


@studio_flows_router.post("/flows/{flow_id}/nodes/{node_id}/infer-output-schema")
async def infer_output_schema(
    flow_id: str,
    node_id: str,
    body: SchemaGenIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> SchemaGenOut:
    """T3.10 (AI half): guess what a Code step produces by reading its source.

    The deterministic half is the better answer whenever it applies — run the
    step and adopt the shape that actually came out. This is the fallback for a
    step with no run to adopt: one needing a credential nobody has wired, one
    with side effects, one written before its upstream exists.

    Gate order is `generate_code`'s, for the same reason — it is the same kind of
    call: authz (centrally, via `ROUTE_TABLE`) → budget → rate limit →
    resolve profile → the call. It shares the codegen rate bucket deliberately:
    the cap exists because each call spends provider money, and a second endpoint
    with its own allowance would just widen the hole.

    Executes nothing, so — like `generate_code` and unlike `test-code` — it is
    not refused on the hosted profile. The result is a *param value*, not code."""
    if body.language not in ("python", "javascript"):
        raise ApiError(422, "validation_error", f"unknown language {body.language!r}")
    if not body.code.strip():
        raise ApiError(422, "validation_error", "Write some code first — there's nothing to read.")

    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # P4.9: 402 before spending
    await _check_code_gen_rate(request, ctx.workspace_id)  # TI-6: 429 at the cap

    if deps.crypto is None:
        raise ApiError(503, "unavailable", "AI generation isn't configured on this deployment.")
    from tamtree_server.modelresolver import PostgresModelResolver

    resolver = PostgresModelResolver(deps.db, deps.crypto)
    raw = await resolver.resolve_profile(ctx.workspace_id, body.model_profile)
    if raw is None:
        raise ApiError(
            422,
            "validation_error",
            "No model is set up for this workspace yet. Add one under Models first.",
        )

    input_names, _packages = await _code_node_context(deps, ctx.workspace_id, flow_id, node_id)
    _, sample_items, _ = await _code_run_scope(deps, ctx.workspace_id, flow_id, node_id, None)
    # MC-7, exactly as codegen: the sample is redacted before it leaves the
    # deployment, and the slot is dropped entirely when no PII detector is wired.
    sample = await apply_redactor(
        redact_sample(sample_items),
        deps.registry.guardrails().get("pii"),
        ctx.workspace_id,
    )
    messages = build_schema_messages(
        body.code, language=body.language, input_names=input_names, sample=sample
    )

    from tamtree_ai.models import ModelProfile, billed_cost_of_response, build_router

    profile = ModelProfile.model_validate(raw)
    try:
        # `cast` for the same reason as `generate_code`: LiteLLM types `messages`
        # as a union of provider TypedDicts.
        response = await build_router([profile]).acompletion(
            model=profile.name, messages=cast(Any, messages)
        )
    except Exception as error:  # TI-7: a provider error must not carry its payload
        logger.warning("schema.infer provider call failed", exc_info=True)
        raise ApiError(
            502, "upstream_error", "The model couldn't be reached. Try again in a moment."
        ) from error

    schema, summary = parse_schema_reply(str(response.choices[0].message.content or ""))
    raw_usage = getattr(response, "usage", None)
    usage = {
        "tokens_in": int(getattr(raw_usage, "prompt_tokens", 0) or 0),
        "tokens_out": int(getattr(raw_usage, "completion_tokens", 0) or 0),
    }
    # T3: these counts used to go only into the audit-log metadata below —
    # measured, recorded somewhere useless for cost, and never billed to
    # anyone. `schema.infer` is authoring spend, so it ledgers with a NULL
    # `run_id` like knowledge ingest; the flow node is what makes the row
    # dedupe and what makes it explicable to a user reading their bill.
    await record_usage(
        deps.db,
        workspace_id=ctx.workspace_id,
        node_id=node_id_for(NS_SCHEMA_INFER, flow_id, node_id),
        provider=profile.provider,
        model=profile.model,
        tokens_in=usage["tokens_in"],
        tokens_out=usage["tokens_out"],
        # T3: as in `code.generate` above — the billed figure is on the
        # response, and dropping it estimated spend that was already priced.
        cost_usd=billed_cost_of_response(response),
    )

    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            # SEC-H1. `found` rather than the schema itself: the audit log is not
            # where a param value belongs, and whether the assist produced
            # anything is the part worth being able to ask about later.
            action="schema.ai_infer",
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
            metadata={
                "language": body.language,
                "model_profile_id": raw.get("id"),
                "found": schema is not None,
                **usage,
            },
        )

    return SchemaGenOut(
        json_schema=schema,
        summary=sanitize_error(summary) if summary else "",
        model_profile_id=str(raw.get("id")) if raw.get("id") else None,
        usage=usage,
    )


# -- run progress ---------------------------------------------------------------

# OB-T1 trace reads: a page the panel can render at once, and a ceiling that
# keeps one request from pulling a whole chatty crew run into memory.

_MAX_FILTER_DAYS = 3650


def _clamp_days(value: int, field: str) -> int:
    if value < 0:
        raise ApiError(422, "validation_error", f"{field} must not be negative")
    return min(value, _MAX_FILTER_DAYS)


def _studio_run_filters(
    alias: str,
    *,
    flow_id: str | None,
    status: str | None,
    trust_status: str | None,
    since: int | None,
    until: int | None,
) -> tuple[list[str], dict[str, Any]]:
    """The executions list's filters as predicates over `runs` (`alias` is
    its name in the caller's FROM), shared by the flat list and the grouped
    one so "only the failures" means the same rows in both. Each only narrows;
    the caller ANDs them with the workspace pin."""
    # `flow_id` and `status` are the predicates `/v1` shares (engine API B3).
    where, params = run_list_predicates(
        alias, flow_id=flow_id, statuses=status.split(",") if status is not None else []
    )
    if trust_status is not None:
        # OB2-T8: same comma-list shape as `status` — "show me every run the
        # guardrails acted on" is `blocked,escalated,regenerated,redacted,flagged`,
        # and an unknown rung is a 422 rather than a silently empty list.
        wanted_trust = [value.strip() for value in trust_status.split(",") if value.strip()]
        unknown_trust = sorted(set(wanted_trust) - TRUST_STATUSES)
        if unknown_trust:
            raise ApiError(
                422, "validation_error", f"unknown trust_status: {', '.join(unknown_trust)}"
            )
        if wanted_trust:
            where.append(f"{alias}.trust_status = ANY(CAST(:trust_statuses AS text[]))")
            params["trust_statuses"] = wanted_trust
    if since is not None:
        where.append(f"{alias}.created_at >= now() - make_interval(days => :since)")
        params["since"] = _clamp_days(since, "since")
    if until is not None:
        where.append(f"{alias}.created_at <= now() - make_interval(days => :until)")
        params["until"] = _clamp_days(until, "until")
    # conversation-debugging L1 (P2-b): a turn tried on the draft is scratch
    # work, found from its turn's inspector, never listed.
    where.append(f"{alias}.replay_scope IS DISTINCT FROM 'turn'")
    return where, params


# list-sort-filter LS5: what the executions list can be ordered by. `started`
# is the run id (uuid7, so time order) for a run and `last_active_at` for a
# chat; the two figures are the ones the row shows, null where the row shows
# `—`. A run still going has no duration yet and has not totalled its cost.
_RUN_SORT_KEYS: dict[str, str | None] = {
    "started": None,
    "duration": (
        "CASE WHEN r.started_at IS NULL OR r.completed_at IS NULL THEN NULL ELSE"
        " (EXTRACT(EPOCH FROM (r.completed_at - r.started_at)) * 1000)::bigint END"
    ),
    "cost": ("CASE WHEN r.status IN ('queued', 'running') THEN NULL ELSE r.total_cost_usd END"),
}

#: No index serves an order by cost or duration, so those read a window of
#: `created_at` (on `runs_workspace_id_created_at_idx`) and sort it: this many
#: days when the caller names none (decision O1).
SORT_WINDOW_DAYS = 30


def runs_page_sql(where: list[str], order: str, *, sort_key: str | None = None) -> str:
    """One page of the executions list: choose the page's run ids first, on
    `runs` alone, then build the full rows for just those.

    `_STUDIO_RUN_SELECT` carries a per-run step-count lateral and two
    correlated lookups. Applied to the filtered set before the limit, the
    planner evaluates them for every matching run of the workspace and only
    then sorts, so a busy workspace paid for its whole history on every poll
    whatever the index. The `MATERIALIZED` page keeps the expensive part to
    the rows actually returned, fetched by primary key (`= ANY(ARRAY(…))`, not
    `IN`, which the planner may turn into a hash join over the whole tenant).
    `order` is the ` ORDER BY … LIMIT …` tail; it applies to both halves so
    the page and its rows agree. With `sort_key` the select also returns that
    figure as `sort_key`, for a keyset cursor. `make perf-check` runs this
    statement."""
    select = _STUDIO_RUN_SELECT
    inner = "r.id"
    if sort_key is not None:
        select = select.replace("SELECT ", f"SELECT {sort_key} AS sort_key, ", 1)
        inner = f"r.id, {sort_key} AS sort_key"
    return (
        f"WITH page AS MATERIALIZED (SELECT {inner} FROM runs r"
        f" WHERE {' AND '.join(where)}{order})"
        f" {select} WHERE r.id = ANY(ARRAY(SELECT id FROM page)){order}"
    )


def _by_run_id(direction: str) -> str:
    """The executions list's default order. `workspace_id` is pinned by
    equality, so leading with it changes nothing in the result; it is there
    so the order is `runs_workspace_id_id_idx`'s and only that index serves it
    without a sort. Ordered by `id` alone, the planner prefers walking the
    primary key and filtering by workspace — fine for a busy tenant, and for
    a quiet one with old history a walk through every newer run of every
    other tenant."""
    return f" ORDER BY r.workspace_id {direction}, r.id {direction} LIMIT :limit"


def _run_order(order: str) -> tuple[str, bool]:
    """`order` as `(key, descending)`: `-cost` is the most expensive first.
    An unknown key is a 422, never a silently unsorted list."""
    descending = order.startswith("-")
    key = order[1:] if descending else order
    if key not in _RUN_SORT_KEYS:
        allowed = ", ".join(f"{name}, -{name}" for name in _RUN_SORT_KEYS)
        raise ApiError(422, "validation_error", f"unknown order: {order} (one of {allowed})")
    return key, descending


@studio_flows_router.get("/runs")
async def list_runs(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    flow_id: str | None = None,
    status: str | None = None,
    trust_status: str | None = None,
    since: int | None = None,
    until: int | None = None,
    conversation_id: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    order: str = "-started",
) -> StudioRunPage:
    """The executions list (P2.7): the workspace's runs newest first (uuid7
    run ids are time-ordered), optionally narrowed.

    The OB-T7 filters are all `AND`ed and all narrowing — none of them can
    widen the query past the tenant, which stays pinned by `workspace_id` plus
    RLS. `status` is a comma list so "only the failures" is one request;
    an unknown value is a 422 rather than a silently unfiltered list.
    `trust_status` (OB2-T8) has the same shape over a different question —
    what the guardrails did to the run, which is independent of how it ended.

    `since`/`until` are **days ago**, bounding `created_at` — the column
    `runs_workspace_id_created_at_idx` is keyed on, so a date-ranged query
    stays on the index. (`runs` is not partitioned, so there is no pruning
    requirement here, unlike `run_events`.)

    `conversation_id` (chat run grouping A1) narrows to one conversation's
    turns, on `runs_workspace_conversation_idx`. Still newest first: the
    caller that wants a transcript order reverses one page, and the cursor
    stays the plain run id every other caller passes.

    `order` (list-sort-filter LS5) is `started`, `duration` or `cost`, `-`
    for largest first; `-started` is the default. A run with no figure (still
    going) sorts last either way. Ordering by `started` keeps the plain run-id
    cursor; the other two page on an opaque `(figure, id)` cursor, valid only
    with the `order` that made it. Without `since` they read the last
    `SORT_WINDOW_DAYS` days, since no index serves them.
    """
    sort_key, descending = _run_order(order)
    sort_sql = _RUN_SORT_KEYS[sort_key]
    if sort_sql is not None and since is None:
        since = SORT_WINDOW_DAYS
    if sort_sql is None:
        limit, cursor = _page_query(limit, cursor)
    else:
        limit = max(1, min(limit, MAX_PAGE_LIMIT))
    shared, params = _studio_run_filters(
        "r", flow_id=flow_id, status=status, trust_status=trust_status, since=since, until=until
    )
    scope, scope_params = flow_filter(authz, "read:runs", "r.flow_id")
    where = ["r.workspace_id = :ws", scope, *shared]
    params |= {"ws": ctx.workspace_id, "limit": limit, **scope_params}
    if conversation_id is not None:
        where.append("r.conversation_id = :conversation_id")
        params["conversation_id"] = _uuid_param(conversation_id, "conversation_id")
    direction = "DESC" if descending else "ASC"
    if sort_sql is None:
        if cursor is not None:
            where.append(f"r.id {'<' if descending else '>'} :cursor")
            params["cursor"] = cursor
        async with _tx(deps, ctx.workspace_id) as conn:
            rows = (
                await conn.execute(
                    text(runs_page_sql(where, _by_run_id(direction))),
                    params,
                )
            ).all()
        return StudioRunPage(
            items=[_studio_run_out(row) for row in rows],
            next_cursor=str(rows[-1].id) if len(rows) == limit else None,
        )
    ks = keyset(cursor, limit, key=sort_sql, row_id="r.id", descending=descending, numeric_key=True)
    # The figure rides along as `sort_key` so the cursor is the value the
    # database compared, not one recomputed in Python.
    if ks.where:
        where.append(ks.where.removeprefix(" AND "))
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(runs_page_sql(where, ks.order, sort_key=sort_sql)),
                params | ks.params,
            )
        ).all()
    page, next_cursor = ks.page(rows, "sort_key")
    return StudioRunPage(items=[_studio_run_out(row) for row in page], next_cursor=next_cursor)


def _uuid_param(value: str, field: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as error:
        raise ApiError(422, "validation_error", f"invalid {field}") from error


# Chat run grouping A2: the grouped list's two streams, and the rank of each
# `kind` at an equal timestamp — the page is ordered `(ts, kind, id)` DESC, so
# at the same instant a run sorts above a conversation.
_GROUP_KINDS = ("conversation", "run")


def _encode_group_cursor(ts: datetime, kind: str, item_id: str) -> str:
    return base64.urlsafe_b64encode(f"{ts.isoformat()}|{kind}|{item_id}".encode()).decode()


def _decode_group_cursor(cursor: str) -> tuple[datetime, str, str]:
    """Opaque keyset cursor over the merged `(ts, kind, id)` order. All three:
    a run's `created_at` can equal a conversation's `last_active_at`."""
    try:
        stamp, kind, item_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        if kind not in _GROUP_KINDS:
            raise ValueError(kind)
        return datetime.fromisoformat(stamp), kind, str(uuid.UUID(item_id))
    except (binascii.Error, UnicodeDecodeError, ValueError) as error:
        raise ApiError(422, "validation_error", "invalid cursor") from error


def _stream_after(
    kind: str,
    ts_col: str,
    id_col: str,
    cursor: tuple[datetime, str, str],
    *,
    descending: bool = True,
) -> str:
    """One stream's half of "after the cursor" in `(ts, kind, id)` order.
    `kind` is constant within a stream, so the triple collapses to a predicate
    on `(ts, id)` that its index can serve — a row comparison with a literal in
    the middle could not."""
    _, cursor_kind, _ = cursor
    op = "<" if descending else ">"
    if kind == cursor_kind:
        return f"({ts_col}, {id_col}) {op} (CAST(:c_ts AS timestamptz), CAST(:c_id AS uuid))"
    # At an equal ts this stream's rows come after the cursor's when its kind
    # is further along the order: below it descending, above it ascending.
    ties_after = (_GROUP_KINDS.index(kind) < _GROUP_KINDS.index(cursor_kind)) == descending
    return f"{ts_col} {op}{'=' if ties_after else ''} CAST(:c_ts AS timestamptz)"


# LS5: a conversation's figure under a cost or duration order is its total,
# the one its row shows (`_conversation_rollups` sums the same way).
_CONVERSATION_SORT_TOTALS = {
    "cost": "COALESCE(sum(r2.total_cost_usd), 0)",
    "duration": (
        "COALESCE(sum((EXTRACT(EPOCH FROM (r2.completed_at - r2.started_at)) * 1000)::bigint)"
        " FILTER (WHERE r2.started_at IS NOT NULL AND r2.completed_at IS NOT NULL), 0)"
    ),
}


async def _conversation_rollups(
    conn: AsyncConnection,
    workspace_id: str,
    conversation_ids: list[str],
    *,
    matched: str = "true",
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Each conversation's totals over its runs (A2, and A7's header): turns,
    how many `matched` (a predicate over `r`), failed turns, the first turn,
    the usage rollup and the latest turn's id. One pass per conversation on
    `runs_workspace_conversation_idx`, only for the ids asked for. A
    conversation with no run is absent from the answer."""
    rows = (
        await conn.execute(
            text(
                "SELECT c.id, c.flow_id, f.name AS flow_name, c.created_at, c.last_active_at,"
                " c.end_user_id, agg.*, first_message.title, last_said.last_reply,"
                " rated.rated_up, rated.rated_down,"
                " turn_steps.step_count, cost_basis.pinned_steps, cost_basis.metered_steps,"
                " cost_basis.unpriced_steps"
                " FROM conversations c JOIN flows f ON f.id = c.flow_id"
                " CROSS JOIN LATERAL (SELECT count(*) AS turns,"
                f" count(*) FILTER (WHERE {matched}) AS matching_turns,"
                " count(*) FILTER (WHERE r.status = 'failed') AS failed_turns,"
                " count(*) FILTER (WHERE r.trust_status <> 'clean') AS flagged_turns,"
                " min(r.created_at) AS first_at,"
                " max(r.created_at) AS latest_at,"
                " COALESCE(sum(r.total_cost_usd), 0) AS total_cost_usd,"
                " COALESCE(sum(r.tokens_in), 0) AS tokens_in,"
                " COALESCE(sum(r.tokens_out), 0) AS tokens_out,"
                # run-detail-usefulness N4: the turns' wall clock, summed over the
                # finished ones — a turn still going adds its time when it ends,
                # the rule the cost above follows. Same span `runDurationMs` draws.
                " COALESCE(sum("
                "(EXTRACT(EPOCH FROM (r.completed_at - r.started_at)) * 1000)::bigint)"
                " FILTER (WHERE r.started_at IS NOT NULL AND r.completed_at IS NOT NULL), 0)"
                " AS duration_ms,"
                # No max(uuid) aggregate; uuid7 ids sort by time.
                " (array_agg(r.id ORDER BY r.id DESC))[1] AS latest_id"
                " FROM runs r WHERE r.workspace_id = c.workspace_id"
                " AND r.conversation_id = c.id) agg"
                # Its name: the first message said in it (UNIQUE (conversation_id, seq)).
                " LEFT JOIN LATERAL (SELECT left(m.payload->>'content', 120) AS title"
                " FROM conversation_messages m WHERE m.conversation_id = c.id"
                " AND m.kind = 'message' AND COALESCE(m.payload->>'content', '') <> ''"
                " ORDER BY m.seq LIMIT 1) first_message ON true"
                # F5: the latest turn's last reply (B1's `said` think, the lead's
                # own). A run's events are written at or after the run, which is
                # the floor that prunes run_events' partitions.
                " LEFT JOIN LATERAL (SELECT left(e.payload->>'summary', 120) AS last_reply"
                " FROM run_events e WHERE e.workspace_id = c.workspace_id"
                " AND e.run_id = agg.latest_id AND e.created_at >= agg.latest_at"
                " AND e.event = 'think' AND e.member IS NULL"
                " AND e.payload->>'said' = 'true'"
                " ORDER BY e.seq DESC LIMIT 1) last_said ON true"
                # L3: each turn's newest rating, either source; append-only
                # feedback, so the newest row is the turn's thumb.
                " LEFT JOIN LATERAL (SELECT count(*) FILTER (WHERE latest.rating >= 4) AS rated_up,"
                " count(*) FILTER (WHERE latest.rating <= 2) AS rated_down"
                " FROM (SELECT DISTINCT ON (fb.run_id) fb.rating FROM feedback fb"
                " JOIN runs fr ON fr.id = fb.run_id"
                " WHERE fr.workspace_id = c.workspace_id AND fr.conversation_id = c.id"
                " ORDER BY fb.run_id, fb.created_at DESC, fb.id DESC) latest) rated ON true"
                # run-detail-usefulness C3: the step counts behind the total, over
                # every turn — the same three `_STUDIO_RUN_SELECT` gives one run —
                # so a zero can say "No spend" or "—" rather than always `free`.
                " CROSS JOIN LATERAL (SELECT count(*) AS step_count,"
                " count(*) FILTER (WHERE s.origin = 'pinned') AS pinned_steps,"
                " count(*) FILTER (WHERE s.cost_source IS NOT NULL) AS metered_steps,"
                " count(*) FILTER (WHERE s.cost_source = 'unpriced') AS unpriced_steps"
                " FROM runs sr JOIN run_steps s ON s.run_id = sr.id"
                " WHERE sr.workspace_id = c.workspace_id AND sr.conversation_id = c.id"
                " AND s.workspace_id = c.workspace_id) cost_basis"
                # C4: each turn's steps as its run row counts them (a crew's
                # stored tree count, else its rows), so the chat's total is the
                # sum of what its turns say.
                " CROSS JOIN LATERAL (SELECT COALESCE(SUM(COALESCE(sr.crew_step_count,"
                " (SELECT count(*) FROM run_steps s WHERE s.run_id = sr.id"
                " AND s.workspace_id = sr.workspace_id))), 0) AS step_count"
                " FROM runs sr WHERE sr.workspace_id = c.workspace_id"
                " AND sr.conversation_id = c.id) turn_steps"
                " WHERE c.workspace_id = :ws AND c.id = ANY(CAST(:ids AS uuid[]))"
                " AND agg.turns > 0"
            ),
            (params or {}) | {"ws": workspace_id, "ids": conversation_ids},
        )
    ).all()
    return {str(row.id): row for row in rows}


@studio_flows_router.get("/runs/grouped")
async def list_runs_grouped(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    flow_id: str | None = None,
    status: str | None = None,
    trust_status: str | None = None,
    since: int | None = None,
    until: int | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    q: str | None = None,
    order: str = "-started",
) -> StudioRunGroupPage:
    """The executions list with each conversation's turns folded into one row
    (chat run grouping A2). A separate route rather than a `group=` flag on
    `/api/runs`: one route answering two shapes would make its response
    model a union for every caller.

    **Two keyset streams, merged.** Runs with no conversation, newest
    `created_at` first, on `runs_workspace_id_created_at_idx`; and
    conversations with at least one matching run, newest `last_active_at`
    first, on `conversations_workspace_id_last_active_at_idx`. Each stream
    yields at most `limit` ids and the outer query keeps the top `limit` of
    both. `GROUP BY COALESCE(conversation_id, id)` would aggregate every run
    in the workspace before the `LIMIT`, with no index able to serve the sort.

    **Filters are the flat list's, and any turn matches (O1).** A conversation
    is listed when one of its runs matches, and `matching_turns` counts those.
    A conversation created but never written to has no run and never appears.

    **Moving rows.** Routing bumps `last_active_at` on every message, so a
    chat written to while someone pages jumps above their cursor: it is out
    of their view until they refresh, and never shown twice.

    Totals, the turn counts and `latest` are computed only for the page's
    conversations, each a pass over its runs on
    `runs_workspace_conversation_idx`.

    **`q` searches what was said (conversation debugging F5).** A
    conversation is listed when a person's message in it, or a reply the lead
    gave in any of its turns, contains `q` (case-insensitive; `%` and `_` are
    literal). A run outside any conversation has neither, so it is left out
    while searching. No index serves the match: each candidate conversation's
    messages and its runs' `said` events are scanned, which the other filters
    (`since` above all) keep small.

    **`order` is the flat list's (LS5).** `started` keeps the two indexed
    streams in either direction. `cost` and `duration` rank a run by its own
    figure and a conversation by its totals over every turn — what its row
    shows — so both streams are read whole within the window (`since`,
    `SORT_WINDOW_DAYS` when absent), merged, and paged on `(figure, kind, id)`.
    """
    limit = max(1, min(limit, MAX_PAGE_LIMIT))
    sort_key, descending = _run_order(order)
    sort_sql = _RUN_SORT_KEYS[sort_key]
    if sort_sql is not None and since is None:
        since = SORT_WINDOW_DAYS
    after = _decode_group_cursor(cursor) if cursor is not None and sort_sql is None else None
    filters, params = _studio_run_filters(
        "r", flow_id=flow_id, status=status, trust_status=trust_status, since=since, until=until
    )
    run_scope, scope_params = flow_filter(authz, "read:runs", "r.flow_id")
    conversation_scope, _ = flow_filter(authz, "read:runs", "c.flow_id")
    params |= {"ws": ctx.workspace_id, "limit": limit, **scope_params}
    run_where = ["r.workspace_id = :ws", "r.conversation_id IS NULL", run_scope, *filters]
    conversation_where = [
        "c.workspace_id = :ws",
        conversation_scope,
        "EXISTS (SELECT 1 FROM runs r WHERE r.workspace_id = c.workspace_id"
        f" AND r.conversation_id = c.id{''.join(f' AND {p}' for p in filters)})",
    ]
    if flow_id is not None:
        # The EXISTS already narrows to the flow; this lets the planner skip a
        # conversation of another flow without probing its runs.
        conversation_where.append("c.flow_id = :flow_id")
    needle = (q or "").strip()
    if needle:
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params["q"] = f"%{escaped}%"
        run_where.append("false")
        conversation_where.append(
            "(EXISTS (SELECT 1 FROM conversation_messages m WHERE m.conversation_id = c.id"
            " AND m.kind = 'message' AND m.payload->>'content' ILIKE :q)"
            " OR EXISTS (SELECT 1 FROM runs rq JOIN run_events e"
            " ON e.workspace_id = rq.workspace_id AND e.run_id = rq.id"
            " AND e.created_at >= rq.created_at"
            " WHERE rq.workspace_id = c.workspace_id AND rq.conversation_id = c.id"
            " AND e.event = 'think' AND e.member IS NULL AND e.payload->>'said' = 'true'"
            " AND e.payload->>'summary' ILIKE :q))"
        )
    direction = "DESC" if descending else "ASC"
    if after is not None:
        params |= {"c_ts": after[0], "c_id": after[2]}
        run_where.append(_stream_after("run", "r.created_at", "r.id", after, descending=descending))
        conversation_where.append(
            _stream_after("conversation", "c.last_active_at", "c.id", after, descending=descending)
        )
    if sort_sql is None:
        page_sql = (
            "SELECT ts, kind, id FROM ("
            " (SELECT r.created_at AS ts, 'run' AS kind, r.id FROM runs r"
            f" WHERE {' AND '.join(run_where)}"
            f" ORDER BY r.created_at {direction}, r.id {direction} LIMIT :limit)"
            " UNION ALL"
            " (SELECT c.last_active_at AS ts, 'conversation' AS kind, c.id"
            f" FROM conversations c WHERE {' AND '.join(conversation_where)}"
            f" ORDER BY c.last_active_at {direction}, c.id {direction} LIMIT :limit)"
            f") merged ORDER BY ts {direction}, kind {direction}, id {direction} LIMIT :limit"
        )
    else:
        merged_where = "true"
        if cursor is not None:
            number, (after_kind, after_id) = decode_numeric_cursor(cursor, parts=3)
            if after_kind not in _GROUP_KINDS:
                raise ApiError(422, "validation_error", "invalid cursor")
            params |= {"c_kind": after_kind, "c_id": _uuid_param(after_id, "cursor")}
            if number is not None:
                params["c_key"] = number
            merged_where = after_predicate(
                "sort_key",
                [("kind", ":c_kind"), ("id", "CAST(:c_id AS uuid)")],
                key_param="CAST(:c_key AS numeric)",
                key_is_null=number is None,
                descending=descending,
            )
        page_sql = (
            "SELECT sort_key, kind, id FROM ("
            f" SELECT {sort_sql} AS sort_key, 'run' AS kind, r.id FROM runs r"
            f" WHERE {' AND '.join(run_where)}"
            " UNION ALL"
            " SELECT totals.sort_key, 'conversation' AS kind, c.id FROM conversations c"
            f" CROSS JOIN LATERAL (SELECT {_CONVERSATION_SORT_TOTALS[sort_key]} AS sort_key"
            " FROM runs r2 WHERE r2.workspace_id = c.workspace_id"
            " AND r2.conversation_id = c.id) totals"
            f" WHERE {' AND '.join(conversation_where)}"
            f") merged WHERE {merged_where}"
            f" ORDER BY sort_key {direction} NULLS LAST, kind {direction}, id {direction}"
            " LIMIT :limit"
        )
    matched = " AND ".join(filters) or "true"
    async with _tx(deps, ctx.workspace_id) as conn:
        page = (await conn.execute(text(page_sql), params)).all()
        run_ids = [str(row.id) for row in page if row.kind == "run"]
        conversation_ids = [str(row.id) for row in page if row.kind == "conversation"]
        groups: dict[str, Any] = {}
        if conversation_ids:
            group_params = {
                k: v for k, v in params.items() if k not in ("c_ts", "c_id", "c_kind", "c_key")
            }
            groups = await _conversation_rollups(
                conn, ctx.workspace_id, conversation_ids, matched=matched, params=group_params
            )
        wanted = run_ids + [str(row.latest_id) for row in groups.values()]
        runs: dict[str, StudioRunOut] = {}
        if wanted:
            run_rows = (
                await conn.execute(
                    text(
                        f"{_STUDIO_RUN_SELECT} WHERE r.workspace_id = :ws"
                        " AND r.id = ANY(CAST(:ids AS uuid[]))"
                    ),
                    {"ws": ctx.workspace_id, "ids": wanted},
                )
            ).all()
            runs = {str(row.id): _studio_run_out(row) for row in run_rows}
    items: list[StudioRunGroupItem] = []
    for row in page:
        item_id = str(row.id)
        if row.kind == "run":
            items.append(StudioRunGroupItem(kind="run", run=runs[item_id]))
            continue
        group = groups[item_id]
        items.append(
            StudioRunGroupItem(
                kind="conversation",
                conversation=StudioConversationGroupOut(
                    conversation_id=item_id,
                    flow_id=str(group.flow_id),
                    flow_name=group.flow_name,
                    turns=group.turns,
                    matching_turns=group.matching_turns,
                    failed_turns=group.failed_turns,
                    first_at=group.first_at,
                    last_active_at=group.last_active_at,
                    latest=runs[str(group.latest_id)],
                    title=group.title,
                    end_user_id=str(group.end_user_id) if group.end_user_id else None,
                    total_cost_usd=float(group.total_cost_usd),
                    tokens_in=int(group.tokens_in),
                    tokens_out=int(group.tokens_out),
                    flagged_turns=int(group.flagged_turns),
                    last_reply=group.last_reply,
                    rated_up=int(group.rated_up or 0),
                    rated_down=int(group.rated_down or 0),
                    pinned_steps=int(group.pinned_steps),
                    metered_steps=int(group.metered_steps),
                    unpriced_steps=int(group.unpriced_steps),
                    step_count=int(group.step_count),
                    duration_ms=int(group.duration_ms),
                ),
            )
        )
    last = page[-1] if len(page) == limit else None
    next_cursor = None
    if last is not None:
        next_cursor = (
            _encode_group_cursor(last.ts, last.kind, str(last.id))
            if sort_sql is None
            else encode_numeric_cursor(last.sort_key, last.kind, str(last.id))
        )
    return StudioRunGroupPage(items=items, next_cursor=next_cursor)


@studio_flows_router.get("/runs/{run_id}")
async def get_run(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioRunOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_run(conn, ctx.workspace_id, run_id)
    out = _studio_run_out(row)
    return out.model_copy(update={"error_details": await _error_details(deps, row)})


async def _error_details(deps: V1Deps, row: Any) -> ErrorDetailsOut | None:
    """D-E8: the operator's capture, joined onto the run — or nothing at all.

    Read on a *second* connection, deliberately: `deps.db` is the tenant request
    role, which has no grant on `error_reports` and must keep none. The engine
    used here is the owner's, and it is only in `deps` when the deployment set
    the flag — so the guard below is one `is None`, not a policy every caller
    has to remember.

    Best-effort: an unreadable report must not turn a viewable failed run into a
    500. The banner is the contract; this is the operator's extra.
    """
    if deps.error_details_db is None or row.error is None:
        return None
    from tamtree_server.errorstore import PostgresErrorReportReader

    reader = PostgresErrorReportReader(deps.error_details_db)
    try:
        report = await reader.for_run(str(row.id), ref=row.error.get("ref"))
    except Exception as exc:  # deliberately broad — see the docstring
        logger.warning("error-details join failed for run %s: %s", row.id, exc)
        return None
    if report is None:
        return None
    return ErrorDetailsOut(
        ref=report.ref,
        captured_at=report.created_at,
        activity=report.activity,
        attempt=report.attempt,
        exception_class=report.exception_class,
        message=report.message,
        traceback=report.traceback,
        context=report.context,
    )


@studio_flows_router.get("/runs/{run_id}/steps")
async def get_run_steps(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioStepPage:
    """The run's steps with the usage and timings OB-T5's timeline draws.

    The `usage_ledger` join is a LEFT one on purpose: only steps that spent
    tokens have a ledger row, and a Set node is still a step worth showing.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_run(conn, ctx.workspace_id, run_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT s.step_index, s.node_id, s.node_type, s.status, s.output_ref,"
                    " s.duration_ms, s.error, s.tokens_in, s.tokens_out, s.cost_usd,"
                    " s.cost_source,"
                    " s.iteration, s.items_in, s.items_out, s.ports, s.variables, s.logs,"
                    " s.findings, s.output_preview,"
                    " s.origin, s.source, s.source_run_id, s.stale,"
                    " s.updated_at AS finished_at, u.model, u.provider FROM run_steps s"
                    " LEFT JOIN usage_ledger u"
                    "   ON u.run_id = s.run_id AND u.node_id = s.node_id"
                    " WHERE s.run_id = :id AND s.workspace_id = :ws ORDER BY s.step_index"
                ),
                {"id": run_id, "ws": ctx.workspace_id},
            )
        ).all()
    return StudioStepPage(items=[_studio_step_out(row) for row in rows])


def _studio_step_out(row: Any) -> StudioStepOut:
    finished_at = row.finished_at
    duration_ms = row.duration_ms
    return StudioStepOut(
        step_index=row.step_index,
        node_id=row.node_id,
        node_type=row.node_type,
        status=row.status,
        output_ref=row.output_ref,
        duration_ms=duration_ms,
        error=row.error,
        tokens_in=int(row.tokens_in or 0),
        tokens_out=int(row.tokens_out or 0),
        # Not `or 0`: see `StudioStepOut.cost_usd`.
        cost_usd=None if row.cost_usd is None else float(row.cost_usd),
        cost_source=row.cost_source,
        model=row.model,
        provider=row.provider,
        iteration=row.iteration,
        # S2: passed through as-is, `None` included. Coercing an unmeasured
        # count to `0` here would be the one place that makes a pre-S2 run
        # indistinguishable from a step that genuinely emitted nothing.
        items_in=row.items_in,
        items_out=row.items_out,
        ports=row.ports,
        variables=row.variables,
        logs=row.logs,
        findings=row.findings,
        output_preview=row.output_preview,
        origin=row.origin,
        source=row.source,
        source_run_id=str(row.source_run_id) if row.source_run_id is not None else None,
        stale=bool(row.stale),
        # Derived, not stored — see `StudioStepOut`. No duration, no window.
        started_at=(
            finished_at - timedelta(milliseconds=duration_ms)
            if finished_at is not None and duration_ms is not None
            else None
        ),
        finished_at=finished_at,
    )


@studio_flows_router.get("/runs/{run_id}/events")
async def get_run_events(
    run_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    after_seq: int = 0,
    types: str | None = None,
    limit: int = EVENTS_DEFAULT_LIMIT,
) -> RunEventPage:
    """OB-T1: the run's persisted trace, in `seq` order. The query is shared
    with `/v1/runs/{id}/events` — see `v1.read_run_events`."""
    limit = max(1, min(limit, EVENTS_MAX_LIMIT))
    items = await read_run_events(
        _studio_deps(deps, ctx.workspace_id),
        run_id,
        after_seq=after_seq,
        types=types,
        limit=limit,
    )
    return RunEventPage(
        items=items,
        next_after_seq=items[-1].seq if len(items) == limit else None,
    )


@studio_flows_router.get("/runs/{run_id}/events/{seq}/payload")
async def get_run_event_payload(
    run_id: str, seq: int, ctx: WorkspaceDep, deps: DepsDep
) -> RunEventPayloadOut:
    """OB-T2: the captured prompt and response behind one `llm_call` event —
    or, T6b, the whole tool result behind an `observe` event whose summary was
    cut.

    Addressed by `(run_id, seq)` — never by a client-supplied object key. The
    stored event row is what resolves the key, so a caller cannot walk out of
    this run's prefix into another run's (or another tenant's) objects; RLS
    scopes the row lookup to the caller's workspace on top of that.

    Visibility equals step-output visibility (OB-D2): anyone who can read this
    run's outputs can read its prompts, which is exactly what turning capture
    on means for a workspace.
    """
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        run = await _fetch_run(conn, ctx.workspace_id, run_id)
        row = (
            await conn.execute(
                text(
                    "SELECT payload FROM run_events"
                    " WHERE run_id = :id AND workspace_id = :ws AND seq = :seq"
                    " AND created_at >= :floor"
                ),
                {
                    "id": run_id,
                    "ws": ctx.workspace_id,
                    "seq": seq,
                    "floor": run.created_at - timedelta(days=1),
                },
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"run {run_id} has no trace event {seq}")
    payload = row.payload if isinstance(row.payload, dict) else {}
    # Conversation debugging T6b: an `observe` row's whole tool result, when
    # its summary was cut, is served here too — as one `tool` message.
    result_ref = payload.get("result_ref")
    ref = payload.get("payload_ref") or result_ref
    if not isinstance(ref, str) or not ref:
        raise ApiError(404, "not_found", f"trace event {seq} captured no payload")
    body = await deps.object_store.get_bytes(ref)
    if body is None:
        # Retention or a GDPR erase reclaimed the body while the slim event row
        # is still inside its own window — a gap, not an error.
        raise ApiError(404, "not_found", "the captured payload is no longer stored")
    document = json.loads(body)
    if ref == result_ref:
        return RunEventPayloadOut(
            seq=seq,
            model="",
            provider="",
            truncated=bool(document.get("truncated", False)),
            messages=[
                {
                    "role": "tool",
                    "tool_call_id": payload.get("call_id"),
                    "content": document.get("content", ""),
                }
            ],
            completion={},
        )
    return RunEventPayloadOut(
        seq=seq,
        model=str(payload.get("model") or ""),
        provider=str(payload.get("provider") or ""),
        truncated=bool(document.get("truncated", False)),
        messages=document.get("messages") or [],
        completion=document.get("completion") or {},
    )


@studio_flows_router.get("/runs/{run_id}/approval-attachments/{binary_id}")
async def get_approval_attachment(
    run_id: str, binary_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> Response:
    """V4.3: the bytes of one attachment an approval gate showed its reviewer.

    Addressed by `(run_id, binary_id)` and resolved through the run's own
    `awaiting_human` events — the same rule as `…/events/{seq}/payload`: the
    stored event names the key, never the client. A binary the gate did not
    list is a 404 even when it exists, so this route cannot become a way to
    fetch arbitrary run data; `WorkspaceObjectStore` refuses a key outside the
    caller's workspace on top of RLS scoping the event lookup.

    Every past gate of the run is searched, not just the latest, so a
    decision's audit row stays inspectable after the run has moved on.
    Attachment-only (SEC-E5): `<video>`/`<audio>`/`<img>` ignore
    `Content-Disposition` and play inline; a navigation downloads.
    """
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        run = await _fetch_run(conn, ctx.workspace_id, run_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT payload FROM run_events"
                    " WHERE run_id = :id AND workspace_id = :ws AND event = 'awaiting_human'"
                    " AND created_at >= :floor ORDER BY seq DESC"
                ),
                {
                    "id": run_id,
                    "ws": ctx.workspace_id,
                    "floor": run.created_at - timedelta(days=1),
                },
            )
        ).all()
    entry = _listed_attachment([row.payload for row in rows], binary_id)
    if entry is None:
        raise ApiError(404, "not_found", f"run {run_id} showed no attachment {binary_id}")
    store = WorkspaceObjectStore(deps.object_store, ctx.workspace_id)
    try:
        stream = store.stream_bytes(str(entry["storage_key"])).__aiter__()
        first_chunk = await stream.__anext__()
    except (StopAsyncIteration, ObjectStoreTenantError):
        raise ApiError(404, "not_found", f"attachment {binary_id} has no stored content") from None

    async def _body() -> AsyncIterator[bytes]:
        yield first_chunk
        async for chunk in stream:
            yield chunk

    return StreamingResponse(
        _body(),
        media_type=str(entry.get("mime_type") or "application/octet-stream"),
        headers={
            "Content-Disposition": _content_disposition(
                str(entry.get("file_name") or entry.get("attachment") or binary_id)
            )
        },
    )


def _listed_attachment(payloads: list[Any], binary_id: str) -> dict[str, Any] | None:
    """The attachment entry with `binary_id` from any of the run's approval
    parks, or None. Accepts the stored event whether its detail sits under
    `payload` (the §17.4 envelope) or at the top level."""
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        detail = payload.get("payload")
        detail = detail if isinstance(detail, dict) else payload
        for entry in detail.get("attachments") or []:
            if (
                isinstance(entry, dict)
                and entry.get("binary_id") == binary_id
                and isinstance(entry.get("storage_key"), str)
            ):
                return entry
    return None


@studio_flows_router.get("/runs/{run_id}/nodes/{node_id}/output")
async def get_node_output(
    run_id: str, node_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> NodeOutputOut:
    """The output drawer's payload: the node's persisted `{port: [items]}`."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_run(conn, ctx.workspace_id, run_id)
        row = (
            await conn.execute(
                text(
                    "SELECT output_ref, sent FROM run_steps"
                    " WHERE run_id = :run AND workspace_id = :ws AND node_id = :node"
                ),
                {"run": run_id, "ws": ctx.workspace_id, "node": node_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"run {run_id} has no step for node {node_id}")
    ports: dict[str, list[dict[str, Any]]] = {}
    if row.output_ref:
        payload = await deps.object_store.get_json(str(row.output_ref))
        if isinstance(payload, dict):
            ports = payload
    return NodeOutputOut(
        node_id=node_id,
        output_ref=row.output_ref,
        ports=ports,
        sent=row.sent if isinstance(row.sent, dict) else None,
    )


@studio_flows_router.get("/runs/{run_id}/definition")
async def get_run_definition(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> RunDefinitionOut:
    """The workflow this run executed — the published version, or the draft
    snapshot a test-run froze at launch.

    One route for both, because "which workflow did this run" is one question
    and the caller should not have to know that the answer lives in two places.
    The frontend asked it in two halves and could only answer one, so every
    draft test-run fell back to the *live* draft — a workflow that may have been
    edited a dozen times since — and the run map refused to draw rather than
    draw something that did not happen. It can now draw, because the thing that
    happened is available.

    A pre-snapshot draft run (no `input_ref`) is a 404: there is genuinely no
    record of what it ran, and saying so is the honest answer. Callers that want
    to approximate with the live draft can still do it, knowing that is what
    they are doing.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT flow_id, flow_version, input_ref FROM runs"
                    " WHERE id = :run AND workspace_id = :ws"
                ),
                {"run": run_id, "ws": ctx.workspace_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")
        version = int(row.flow_version or 0)
        if version > 0:
            found = (
                await conn.execute(
                    text(
                        "SELECT definition FROM flow_versions"
                        " WHERE flow_id = :fid AND version = :ver AND workspace_id = :ws"
                    ),
                    {"fid": str(row.flow_id), "ver": version, "ws": ctx.workspace_id},
                )
            ).first()
            if found is None:
                # A pruned version. The run is still readable; its workflow is not.
                raise ApiError(
                    404, "not_found", f"run {run_id} ran version {version}, which is gone"
                )
            return RunDefinitionOut(
                source="version",
                flow_version=version,
                definition=FlowDefinition.model_validate(found.definition),
            )

    # A draft run: the snapshot staged at `draft_definition_key` before it
    # started, which is exactly what the worker executed — written there by
    # `create_test_run` (whose `input_ref` names it), by the eval gateway for a
    # draft eval case run (whose `input_ref` is its trigger input), and by a
    # Studio chat that starts a draft crew (which sets no `input_ref` at all).
    # So the key is the only test: gating on `input_ref` told every crew chat
    # run "can't be drawn" while its snapshot sat there. A pre-snapshot run has
    # no object at the key, and is still the 404 below. Read outside the
    # transaction — it is an object-store fetch, not a query.
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    payload = await deps.object_store.get_json(draft_definition_key(ctx.workspace_id, run_id))
    try:
        definition = FlowDefinition.model_validate(payload)
    except ValidationError:
        definition = None
    if definition is None:
        raise ApiError(404, "not_found", f"run {run_id} has no readable definition snapshot")
    return RunDefinitionOut(source="snapshot", flow_version=0, definition=definition)


@studio_flows_router.get("/runs/{run_id}/output")
async def get_run_output(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> RunOutputOut:
    """The run detail's Output section: the run's own assembled output
    (`runs.output_ref`, populated on a `succeeded` terminal transition).
    Shared with `/v1/runs/{id}/output` — see `v1.read_run_output`."""
    return await read_run_output(_studio_deps(deps, ctx.workspace_id), run_id)


# -- SSE ------------------------------------------------------------------------


@studio_flows_router.get("/runs/{run_id}/stream")
async def stream_run(run_id: str, request: Request, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """§6.10 lifecycle stream as SSE. `Last-Event-ID` (header or `?after=`)
    replays from exactly that stream position; the stream ends after the
    terminal event. Finished runs whose stream has expired end after a short
    grace instead of hanging (fall back to `GET …/steps`)."""
    if deps.events is None:
        raise ApiError(500, "internal", "event stream is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        run = await _fetch_run(conn, ctx.workspace_id, run_id)
    last_event_id = request.headers.get("Last-Event-ID") or request.query_params.get("after")
    return StreamingResponse(
        run_sse_frames(
            deps.events,
            run_id,
            last_event_id=last_event_id,
            terminal_at_connect=str(run.status) in TERMINAL_STATUSES,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# -- conversations (§6.9 studio proxy) -----------------------------------------


def _studio_deps(deps: V1Deps, workspace_id: str) -> V1Deps:
    """Session workspace scopes studio calls; `/v1` stays bootstrap-fixed."""
    return replace(deps, workspace_id=workspace_id)


@studio_flows_router.post("/conversations", status_code=201)
async def studio_create_conversation(
    body: ConversationCreate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> ConversationOut:
    return await create_conversation(body, _studio_deps(deps, ctx.workspace_id), authz)


@studio_flows_router.post("/runs/{run_id}/human", status_code=202)
async def studio_post_run_decision(
    run_id: str, body: RunDecisionIn, ctx: WorkspaceDep, deps: DepsDep
) -> MessageAccepted:
    """Answer a run parked on an approval gate, from the run detail. The
    session context rides along so the audit row names the person who
    approved — the route is HANDLER_OWNED, so the sweep leaves it alone."""
    return await post_run_decision(run_id, body, _studio_deps(deps, ctx.workspace_id), ctx)


@studio_flows_router.post("/runs/{run_id}/cancel", status_code=202)
async def studio_cancel_run(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> MessageAccepted:
    """The run detail's Stop button — see `cancel_run` (v1.py) for the
    mechanism. The session context rides along for the audit row, same as
    `/human`; the route is HANDLER_OWNED so the sweep leaves it alone."""
    return await cancel_run(run_id, _studio_deps(deps, ctx.workspace_id), ctx)


@studio_flows_router.post("/conversations/{conversation_id}/message", status_code=202)
async def studio_post_conversation_message(
    conversation_id: str, body: MessageIn, ctx: WorkspaceDep, deps: DepsDep
) -> ConversationMessageAccepted:
    # The session context rides along so a message that starts a run audits
    # `run.trigger` under the real user (the route is HANDLER_OWNED — the
    # sweep skips it; a signal into a live run is not a trigger).
    return await post_conversation_message(
        conversation_id, body, _studio_deps(deps, ctx.workspace_id), ctx
    )


@studio_flows_router.post("/conversations/{conversation_id}/turns/{run_id}/retry", status_code=202)
async def studio_retry_conversation_turn(
    conversation_id: str, run_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> TurnRetryAccepted:
    """The chat's "Retry from where it failed" (answer delivery R1). The
    session context rides along so the retry audits `run.trigger` under the
    real user, as a message does."""
    return await post_conversation_turn_retry(
        conversation_id, run_id, _studio_deps(deps, ctx.workspace_id), ctx
    )


#: A7: turns per page of the conversation view. Each costs one object-store
#: read for its answer, so a 200-turn chat costs at most this many per page.
CONVERSATION_PAGE = 20

#: The persisted events a transcript is read from. `token` is never persisted
#: (0056) and the answer is the run's output, so these two are all there is.
_TRANSCRIPT_EVENTS = ["human_message", "awaiting_human"]


def _user_entry(run_id: str, turn: int, row: Any) -> StudioTranscriptEntry:
    """A `human_message`. An approval verdict is published as a JSON object
    (`_publish_human_message`); a plain reply as its text."""
    content = str(row.payload.get("content") or "")
    decision: str | None = None
    if content.startswith("{"):
        with contextlib.suppress(ValueError):
            parsed = json.loads(content)
            if isinstance(parsed, dict) and "decision" in parsed:
                decision = str(parsed["decision"])
                content = str(parsed.get("message") or "")
    return StudioTranscriptEntry(
        run_id=run_id,
        turn=turn,
        kind="user",
        text=content,
        seq=row.seq,
        created_at=row.created_at,
        decision=decision,
    )


def _answer_payload(doc: Any) -> tuple[bool, Any]:
    """A crew turn's output item, if it has one: `{"answer": …}`, or a CE14
    structured object."""
    try:
        return True, doc["main"][0]["json"]
    except (KeyError, IndexError, TypeError):
        return False, None


def _answer_text(payload: Any, schema: dict[str, Any] | None = None) -> str:
    """The chat text of a turn's output. A structured object reads as the
    live chat showed it (answer delivery A3): its prose field, else JSON."""
    if isinstance(payload, dict) and isinstance(payload.get("answer"), str):
        return str(payload["answer"])
    return answer_text(payload, schema)


async def _turn_answer_schema(
    deps: V1Deps, workspace_id: str, run: StudioRunOut
) -> dict[str, Any] | None:
    """The `output_schema` the turn answered with, from the definition it
    ran: its published version, or a draft chat's snapshot. None when it can
    no longer be read — `answer_text` then picks by length alone."""
    raw: Any = None
    if run.flow_version > 0:
        async with _tx(deps, workspace_id) as conn:
            raw = (
                await conn.execute(
                    text(
                        "SELECT definition FROM flow_versions"
                        " WHERE flow_id = :fid AND version = :ver AND workspace_id = :ws"
                    ),
                    {"fid": run.flow_id, "ver": run.flow_version, "ws": workspace_id},
                )
            ).scalar()
    elif deps.object_store is not None:
        raw = await deps.object_store.get_json(draft_definition_key(workspace_id, run.id))
    nodes = raw.get("nodes") if isinstance(raw, dict) else None
    for node in nodes if isinstance(nodes, list) else ():
        params = node.get("params") if isinstance(node, dict) else None
        if isinstance(params, dict) and params.get("output_schema"):
            with contextlib.suppress(TamtreeRunError):
                return output_schema(params["output_schema"])
    return None


async def _turn_ending(
    deps: V1Deps, workspace_id: str, run: StudioRunOut, row: Any
) -> StudioTranscriptEntry | None:
    """How a turn ended, as its transcript's last line: the answer from its
    output, the error a failed turn broke on, or a notice for a cancel.
    Nothing while the turn is still going — the page streams that one."""
    turn = run.turn or 0
    if run.status == "failed":
        message = (run.error or {}).get("message") or "This turn failed."
        return StudioTranscriptEntry(run_id=run.id, turn=turn, kind="error", text=str(message))
    if run.status == "cancelled":
        return StudioTranscriptEntry(run_id=run.id, turn=turn, kind="notice", text="Cancelled.")
    if run.status != "succeeded" or not row.output_ref or deps.object_store is None:
        return None
    found, payload = _answer_payload(await deps.object_store.get_json(str(row.output_ref)))
    if not found:
        return None
    structured = not (isinstance(payload, dict) and isinstance(payload.get("answer"), str))
    schema = await _turn_answer_schema(deps, workspace_id, run) if structured else None
    text_ = _answer_text(payload, schema)
    raw_citations = payload.get("citations") if isinstance(payload, dict) else None
    citations = (
        [entry for entry in raw_citations if isinstance(entry, dict)]
        if isinstance(raw_citations, list) and not structured
        else None
    )
    return StudioTranscriptEntry(
        run_id=run.id,
        turn=turn,
        kind="answer",
        text=text_,
        created_at=run.completed_at,
        citations=citations or None,
    )


@studio_flows_router.get("/conversations/{conversation_id}")
async def get_studio_conversation(
    conversation_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    before_turn: int | None = None,
) -> StudioConversationOut:
    """A7: one conversation as a transcript — the page a chat is read on,
    where `/runs/{id}` stays the page one turn is debugged on. `/v1` keeps its
    own `GET /v1/conversations/{id}`, untouched (O4).

    The page is the newest `CONVERSATION_PAGE` turns before `before_turn`.
    Their events come from **one** `run_events` read (`run_id = ANY`), bounded
    below by the oldest turn's `created_at` for partition pruning; their
    answers are their outputs, read in parallel. The source is never the
    LangGraph thread: it lives on the ai-worker, where the API cannot read it.
    """
    conversation_id = _uuid_param(conversation_id, "conversation_id")
    if before_turn is not None and before_turn < 1:
        raise ApiError(422, "validation_error", "before_turn must be at least 1")
    async with _tx(deps, ctx.workspace_id) as conn:
        header = (
            await conn.execute(
                text(
                    "SELECT c.id, c.flow_id, f.name AS flow_name, c.created_at,"
                    " c.last_active_at, c.end_user_id, u.display_name AS end_user_name,"
                    " c.preview_untrusted"
                    " FROM conversations c JOIN flows f ON f.id = c.flow_id"
                    " LEFT JOIN end_users u ON u.id = c.end_user_id"
                    " WHERE c.id = :id AND c.workspace_id = :ws"
                ),
                {"id": conversation_id, "ws": ctx.workspace_id},
            )
        ).first()
        if header is None:
            raise ApiError(404, "not_found", f"conversation {conversation_id} not found")
        rollup = (await _conversation_rollups(conn, ctx.workspace_id, [conversation_id])).get(
            conversation_id
        )
        # Every turn's id, in order, is a short index scan even for a long
        # chat; slicing it here keeps `turn` the number the list shows.
        ids = [
            str(row.id)
            for row in (
                await conn.execute(
                    text(
                        "SELECT id FROM runs WHERE workspace_id = :ws"
                        " AND conversation_id = :id ORDER BY id"
                    ),
                    {"ws": ctx.workspace_id, "id": conversation_id},
                )
            ).all()
        ]
        end = len(ids) if before_turn is None else min(before_turn - 1, len(ids))
        start = max(0, end - CONVERSATION_PAGE)
        page_ids = ids[start:end]
        run_rows: Sequence[Any] = ()
        events: Sequence[Any] = ()
        if page_ids:
            run_rows = (
                await conn.execute(
                    text(
                        f"{_STUDIO_RUN_SELECT} WHERE r.workspace_id = :ws"
                        " AND r.id = ANY(CAST(:ids AS uuid[])) ORDER BY r.id"
                    ),
                    {"ws": ctx.workspace_id, "ids": page_ids},
                )
            ).all()
            floor = min(row.created_at for row in run_rows) - timedelta(days=1)
            events = (
                await conn.execute(
                    text(
                        "SELECT run_id, seq, event, created_at, payload FROM run_events"
                        " WHERE workspace_id = :ws AND run_id = ANY(CAST(:ids AS uuid[]))"
                        " AND event = ANY(:events) AND created_at >= :floor"
                        " ORDER BY run_id, seq"
                    ),
                    {
                        "ws": ctx.workspace_id,
                        "ids": page_ids,
                        "events": _TRANSCRIPT_EVENTS,
                        "floor": floor,
                    },
                )
            ).all()
    turns = [_studio_run_out(row) for row in run_rows]
    endings = await asyncio.gather(
        *(
            _turn_ending(deps, ctx.workspace_id, run, row)
            for run, row in zip(turns, run_rows, strict=True)
        )
    )
    by_run: dict[str, list[Any]] = {}
    for event in events:
        by_run.setdefault(str(event.run_id), []).append(event)
    transcript: list[StudioTranscriptEntry] = []
    trimmed: list[str] = []
    for run, ending in zip(turns, endings, strict=True):
        turn = run.turn or 0
        mine = by_run.get(run.id, [])
        # Routing publishes a `human_message` for every message, so a chat
        # turn with none has lost its events — not a turn nobody spoke in.
        if not any(event.event == "human_message" for event in mine):
            trimmed.append(run.id)
        for event in mine:
            if event.event == "human_message":
                transcript.append(_user_entry(run.id, turn, event))
            else:
                transcript.append(
                    StudioTranscriptEntry(
                        run_id=run.id,
                        turn=turn,
                        kind="question",
                        text=str(event.payload.get("prompt") or ""),
                        seq=event.seq,
                        created_at=event.created_at,
                        question_kind=event.payload.get("kind"),
                    )
                )
        if ending is not None:
            transcript.append(ending)
    return StudioConversationOut(
        conversation_id=conversation_id,
        flow_id=str(header.flow_id),
        flow_name=header.flow_name,
        created_at=header.created_at,
        last_active_at=header.last_active_at,
        end_user_id=str(header.end_user_id) if header.end_user_id else None,
        end_user_name=header.end_user_name or None,
        preview_untrusted=bool(header.preview_untrusted),
        turn_count=rollup.turns if rollup else 0,
        failed_turns=rollup.failed_turns if rollup else 0,
        total_cost_usd=float(rollup.total_cost_usd) if rollup else 0.0,
        tokens_in=int(rollup.tokens_in) if rollup else 0,
        tokens_out=int(rollup.tokens_out) if rollup else 0,
        pinned_steps=int(rollup.pinned_steps) if rollup else 0,
        metered_steps=int(rollup.metered_steps) if rollup else 0,
        unpriced_steps=int(rollup.unpriced_steps) if rollup else 0,
        step_count=int(rollup.step_count) if rollup else 0,
        duration_ms=int(rollup.duration_ms) if rollup else 0,
        turns=turns,
        transcript=transcript,
        trimmed_run_ids=trimmed,
        next_before_turn=start + 1 if start > 0 else None,
    )

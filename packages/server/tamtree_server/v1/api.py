"""`/v1` API — minimal surface: flows CRUD, `POST /flows/{id}/run`
(sync ≤ `sync_timeout_ms` else 202, `Idempotency-Key` honored), executions
list/detail, plus the committed OpenAPI snapshot endpoint.

 conventions implemented now: the error envelope, cursor pagination
(`?limit&cursor` → `{"items", "next_cursor"}`), idempotent run replay, and
the sync wait (Redis Streams replay from 0 makes subscribe-then-check
race-free by construction).

Every request authenticates with `Authorization: Bearer
ttk_…` resolved through `api_key_context`, and every route declares its
required scope via `scope(...)` in the decorator — a route without a
declaration fails the collection test in `test_api_keys.py` (default-deny).
The one exception is app construction without `AuthDeps` (tests and the
 kernel smoke inject `V1Deps` directly): with no auth configured, `/v1`
falls back to the injected `V1Deps.workspace_id` exactly as before.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from starlette.routing import Route
from tamtree_engine import (
    CONVERSATION_BUSY,
    SEND_HUMAN_INPUT_UPDATE,
    TERMINAL_STATUSES,
    TQ_CREW,
    CrewRunInput,
    CrewWorkflow,
    FlowValidationError,
    HumanDecision,
    HumanMessage,
    PipelineWorkflow,
    RunInput,
    ValidationIssue,
    check_step_timeouts,
    draft_definition_key,
    partial_run_nodes,
    run_options_key,
    trigger_input_key,
    validate_flow,
)
from tamtree_kernel import RESOURCE_API_VERSION, FlowDefinition, PluginRegistry
from tamtree_kernel.errors import unresolvable_agent
from tamtree_kernel.events import HumanMessageEvent, MessageStatusEvent
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.manifest import NodeManifest
from temporalio.client import WorkflowUpdateFailedError, WorkflowUpdateRPCTimeoutOrCancelledError
from temporalio.exceptions import ApplicationError
from temporalio.service import RPCError, RPCStatusCode

from tamtree_server.agents.conversation_queue import (
    QUEUE_MAX,
    UPDATE_TIMEOUT,
    RoutedMessage,
    TurnStart,
    advance_conversation,
    count_queued,
    crew_workflow_id,
    find_routed,
    insert_message,
    settle,
    start_routed_turn,
)
from tamtree_server.apps.core import STATUS_FAILED as APP_VERSION_FAILED
from tamtree_server.apps.runtime import APP_RUNTIME_FEATURE
from tamtree_server.audit.writer import current_surface, record_audit
from tamtree_server.auth.key_gate import (
    V1_SCOPES,
    V1AuthDep,
    V1AuthzDep,
    rate_limit_headers,
    scope,
    scope_dependency,
)
from tamtree_server.db.tenant import set_tenant, tenant_tx
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import V1Deps, base_deps
from tamtree_server.runs.admission import budget_exceeded_conn, check_budget, check_concurrency
from tamtree_server.runs.child_flows import unpublished_child_flows, unpublished_children_message
from tamtree_server.runs.events import TERMINAL_EVENTS, run_sse_frames
from tamtree_server.runs.plan import RunPlanError, resolve_run_options
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run, start_run
from tamtree_server.runs.views import (
    _RUN_SELECT,
    APPROVAL_SELECT,
    ApprovalOut,
    RunOut,
    _approval_out,
    _park_detail,
    _run_out,
)
from tamtree_server.workspaces.application import EXTENSION_API_PREFIX

_McpEndpoint = Callable[..., Awaitable[None]]
_mcp_http_endpoint: _McpEndpoint | None = None
try:
    from tamtree_server.mcp.server import mcp_http_endpoint as _loaded_mcp_http_endpoint

    _mcp_http_endpoint = _loaded_mcp_http_endpoint
except ModuleNotFoundError:  # kernel-only boot — no `mcp` SDK installed
    pass

# Kept for the modules that import the old private name.
_base_deps = base_deps


logger = logging.getLogger("tamtree.v1")

__all__ = [
    "APPROVAL_SELECT",
    "V1_SCOPES",
    "ApiError",
    "ApprovalOut",
    "FlowValidationApiError",
    "RunOut",
    "V1AuthDep",
    "V1AuthzDep",
    "V1Deps",
    "_run_out",
    "budget_exceeded_conn",
    "check_budget",
    "check_concurrency",
    "extension_openapi",
    "rate_limit_headers",
    "route_conversation_message",
    "router",
    "scope",
    "scope_dependency",
    "validate_definition_for_workspace",
]

router = APIRouter(prefix="/v1")
if _mcp_http_endpoint is not None:
    # `mcp_http_endpoint` is a callable *instance*, so `Route` treats it as a
    # raw ASGI app (`Route` wraps only functions/methods as `func(request)`
    # handlers) and the `mcp` StreamableHTTP manager gets the untouched
    # `(scope, receive, send)`. The full `/v1/mcp` path is spelled out because
    # a manually inserted route bypasses the router's `/v1` prefix.
    router.routes.insert(
        0,
        Route("/v1/mcp", endpoint=_mcp_http_endpoint, methods=["GET", "POST", "DELETE"]),
    )

DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200


class FlowValidationApiError(ApiError):
    """A refused flow definition, in the error language.

    The envelope is unchanged — `code`/`message`/`detail` are what every
    existing client already reads, and `detail` stays the list of human strings
    the CLI prints and `FlowsPage` joins. What is added is `issues`: one RFC 9457
    Problem Details object per defect, carrying the taxonomy code, the category
    that says whose fault it is, and the node/field coordinates the editor
    highlights.

    Adding rather than replacing is the point. A flow that fails publish and a
    flow that fails at 3am now speak one vocabulary, without a client having to
    be updated to keep reading the errors it reads today — which is also why the
    status and envelope code are parameters: the P-AGENTS reference gate has
    answered 409 `conflict` since it was written, and gaining a machine-readable
    issue list is no reason to change the answer clients are coded against.
    """

    def __init__(
        self,
        issues: list[ValidationIssue],
        *,
        status: int = 422,
        code: str = "validation_error",
        message: str = "flow definition is invalid",
    ) -> None:
        super().__init__(status, code, message, detail=[str(issue) for issue in issues])
        self.issues = issues

    def response(self) -> JSONResponse:
        return JSONResponse(
            {
                "error": {
                    "code": self.code,
                    "message": self.message,
                    "detail": self.detail,
                    "issues": [issue.to_error_record().problem_details() for issue in self.issues],
                }
            },
            status_code=self.status,
        )


if TYPE_CHECKING:
    from tamtree_server.auth.authz import Authz


def _deps(request: Request, context: V1AuthDep) -> V1Deps:
    deps = base_deps(request)
    if context is None:
        return deps
    return replace(deps, workspace_id=context.workspace_id)


def _audit_ctx(deps: V1Deps, context: "WorkspaceContext | None") -> "WorkspaceContext":
    """Attribution for hand-audited `/v1` writes: the api-key context
    when key auth is on (its `api_key:{prefix}` principal lands in the row
    metadata via `record_audit`); injected mode (tests / kernel smoke) has no
    key and attributes to the system."""
    if context is not None:
        return context
    return WorkspaceContext(
        workspace_id=deps.workspace_id, principal="system:v1", role=None, scopes=[]
    )


DepsDep = Annotated[V1Deps, Depends(_deps)]


def _tx(deps: V1Deps) -> AbstractAsyncContextManager[AsyncConnection]:
    """One transaction carrying the RLS tenant context."""
    return tenant_tx(deps.db, deps.workspace_id)


# -- schemas ----------------------------------------------------------------


class FlowCreate(BaseModel):
    name: str
    definition: FlowDefinition
    #: Tamtree MCP: `false` creates the flow as a draft only — the
    #: `draft:flows` path. The default publishes version 1 as it always has,
    #: which needs `write:flows`.
    publish: bool = True


class FlowUpdate(BaseModel):
    name: str | None = None
    definition: FlowDefinition | None = None
    #: (additive): the draft revision this edit started
    #: from. Sent: refused 409 `stale_draft` when the draft changed since.
    base_revision_id: str | None = None


class FlowOut(BaseModel):
    id: str
    name: str
    flow_type: str
    version: int
    task_queue: str
    created_at: datetime
    updated_at: datetime


class FlowPublishIn(BaseModel):
    """Optional body of `POST /flows/{id}/publish`:
    what changed in this version, kept on it."""

    note: str | None = Field(default=None, max_length=2000)


class FlowPublishOut(BaseModel):
    """`POST /flows/{id}/publish`: the candidate version staged and
    whether it went live inline (`published`) or is running its promotion
    gate (`pending_gate`)."""

    version: int
    status: Literal["published", "pending_gate"]


class FlowPage(BaseModel):
    items: list[FlowOut]
    next_cursor: str | None


class NodeTypeOut(BaseModel):
    """One installed node type and the manifest `version` currently registered
    on this instance — the pin target `tamtree validate --against` checks against."""

    type: str
    version: int
    #: Tamtree MCP: what the node is, one line, so a catalog search reads
    #: without a manifest fetch per hit. Absent only on a manifest with none.
    display_name: str | None = None
    summary: str | None = None
    category: str | None = None
    kind: str | None = None


class NodeTypesOut(BaseModel):
    """This instance's node registry as a compile/validate target:
    `api_version` is the resource envelope grammar it speaks, `items` the node
    types with the manifest version each is at. A flow pinned above a listed
    version (or naming a type not listed) will not run here."""

    api_version: str
    items: list[NodeTypeOut]


class RunPage(BaseModel):
    items: list[RunOut]
    next_cursor: str | None


class StepOut(BaseModel):
    step_index: int
    node_id: str | None
    node_type: str
    status: str
    output_ref: str | None
    duration_ms: int | None
    error: dict[str, Any] | None
    # The run's `$vars` at the end of this step, as a snapshot. Additive
    # and defaulted, so an integration written against the earlier shape keeps
    # parsing this unchanged. `None` is *never captured* — a run recorded before
    # this shipped, or a row still in its opening `running` state — and `{}` is
    # a measured "this flow declares no variables"; the two are different facts
    # and this surface does not flatten them.
    variables: dict[str, Any] | None = None
    # (F): what this step's code printed, in order. Additive and defaulted
    # like `variables` above, and with the same three-way reading: `None` is
    # *never captured* — a run recorded before this shipped, a row still in its
    # opening `running` state, or a node that runs no authored code at all — and
    # `[]` is a measured "the code ran and printed nothing". Kept as a tail
    # within the store's cap, so a step that printed more than that begins with
    # a truncation marker rather than silently missing its start.
    logs: list[str] | None = None
    # 2.8.0: what the step found about its input,
    # as `{level, message, check?, path?, at?}` objects, errors first. A Cloud
    # Function's reply carries them, on success as well as failure. Same
    # three-way reading as `logs`; capped at 100, with a closing `info` finding
    # saying how many more there were.
    findings: list[dict[str, Any]] | None = None
    # A few fields of the first item this step
    # produced (8 at most, long strings clipped), so a list of steps can say
    # what came out without fetching each output. Additive and defaulted.
    # `None` is a run recorded before this shipped, a row still `running`, or
    # a step that produced nothing; the whole output is behind `output_ref`.
    output_preview: dict[str, Any] | None = None


class StepPage(BaseModel):
    items: list[StepOut]
    next_cursor: str | None


class RunDetail(BaseModel):
    run: RunOut
    steps: list[StepOut]


class RunOutputOut(BaseModel):
    """The run's own assembled output (`runs.output_ref`) — the explicit
    `respond_to_webhook` step if the flow has one, else the last step that
    wrote a doc. `None`/empty ports on a run with no such step (still
    correct: not every flow produces one, and a run still going has none yet).
    Absence of output is not absence of a run, so this is never a 404."""

    output_ref: str | None
    ports: dict[str, list[dict[str, Any]]]


class RunEventOut(BaseModel):
    """One persisted trace event. `payload` is the stored event
    as it went out on the live stream, so a replayed run and a live one render
    through the same code. The event union is append-only: a client must
    ignore an `event` it does not recognise rather than fail on it."""

    seq: int
    event: str
    member: str | None
    iteration: int | None
    step_id: str | None
    created_at: datetime
    payload: dict[str, Any]


class RunEventV1Page(BaseModel):
    items: list[RunEventOut]
    #: The last `seq` returned, as an opaque string — pass it back as
    #: `cursor`. Null when the page came back short (nothing further yet).
    next_cursor: str | None


# -- helpers ----------------------------------------------------------------


def _validate_definition(
    definition: FlowDefinition,
    registry: PluginRegistry,
    *,
    extra_manifests: dict[str, NodeManifest] | None = None,
) -> None:
    """Validate a flow against the node catalog.

    `extra_manifests` carries the workspace's declarative nodes. It is a
    parameter rather than a lookup because this function is called from nine
    places, several of which — the seed, a git-sync import — have no workspace to
    scope a query to; the ones that do resolve it and pass it, through
    `validate_definition_for_workspace` below. `setdefault` keeps the pinning
    precedence: an installed plugin is never displaced by a row.
    """
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}
    for name, manifest in (extra_manifests or {}).items():
        manifests.setdefault(name, manifest)
    try:
        validate_flow(definition, manifests)
    except FlowValidationError as error:
        raise FlowValidationApiError(error.issues) from error


async def validate_definition_for_workspace(
    definition: FlowDefinition,
    registry: PluginRegistry,
    *,
    engine: AsyncEngine,
    workspace_id: str,
) -> None:
    """`_validate_definition`, with this workspace's declarative nodes in scope.

    Every write path a *user* reaches goes through here — save, publish, a change
    proposal, a template or git import — because a flow that could be saved but
    not published (or published but not re-imported) would make a declarative node
    feel like a half-feature. The paths that stay on the plain call are the ones
    with no workspace to ask about: the first-party seed.
    """
    from tamtree_server.platform.settings import Settings
    from tamtree_server.plugins.declarative import resolve_node_manifests

    _validate_definition(
        definition,
        registry,
        extra_manifests=await resolve_node_manifests(
            registry, workspace_id=workspace_id, engine=engine
        ),
    )
    # User write paths only — the seed and a stored flow at run time never
    # see this; the engine clamps whatever they carry.
    if issues := check_step_timeouts(definition, Settings().max_step_timeout_s):
        raise FlowValidationApiError(issues)


def _pinned_skill_versions(definition: FlowDefinition, registry: PluginRegistry) -> list[str]:
    """`skill_version_id`s pinned on Agent root nodes, attachment order."""
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}
    pinned: list[str] = []
    for node in definition.nodes:
        manifest = manifests.get(node.type)
        if manifest is None or manifest.kind != "ai_root":
            continue
        raw = node.params.get("skills")
        if isinstance(raw, list):
            pinned.extend(str(value) for value in raw if value)
    return pinned


# CodeNode.manifest.name: built-in code execution, run in the app's own sandbox.
_CODE_NODE_TYPE = "tamtree.code"

# AppNode.manifest.name: a hosted application, run in the App
# Runtime. A separate product from the Code node, gated on its own feature.
_APP_NODE_TYPE = "tamtree.app"


async def check_compute_entitlements(
    engine: AsyncEngine,
    ctx: WorkspaceContext,
    *,
    registry: PluginRegistry,
    definition: FlowDefinition,
) -> None:
    """Plan gate for compute steps, consulted before a flow that has them is
    published or test-run. Code steps need `code_node` (and `network_egress`
    when they ask for the network); App steps need `app_runtime`. The core
    default (`AllowAllEntitlementGate`) allows everything; a SaaS control plane
    swaps in its own gate via the hook registry. A denial fails
    **closed** with 403 + an `entitlement.denied` audit row.

    Code steps are built-in code execution and run in the app's own sandbox on
    every deployment profile. Their admission never depends on the App
    Runtime: there is no "lift" onto a workspace pod."""
    code_nodes = [node for node in definition.nodes if node.type == _CODE_NODE_TYPE]
    app_nodes = [node for node in definition.nodes if node.type == _APP_NODE_TYPE]
    if not code_nodes and not app_nodes:
        return
    gate = registry.entitlement_gate()
    # The App node, and the one way its admission differs from the Code node's.
    # There is no lift to evaluate here, because there is nothing to
    # lift *from*: an App is an image Pipeline B built for this workspace's
    # runtime, so a deployment without that runtime cannot run it in a weaker
    # sandbox — it cannot run it at all. `app_runtime` is therefore the whole
    # question, and a denial is the upgrade prompt the tier is sold on rather
    # than a security refusal. The core default gate allows it, so self-host is
    # unaffected, exactly as with `code_node`.
    if app_nodes and not await gate.check(ctx.workspace_id, APP_RUNTIME_FEATURE):
        await _audit_entitlement_denied(engine, ctx, feature=APP_RUNTIME_FEATURE)
        raise ApiError(
            403,
            "entitlement_denied",
            "this workspace's plan does not include the App Runtime, which App steps run in",
        )
    if not code_nodes:
        return
    # Any Code node needs `code_node`; a network-enabled one also needs the
    # stricter `network_egress` (raw sockets escape SafeHttpClient).
    features = ["code_node"]
    if any(bool(node.params.get("allow_network")) for node in code_nodes):
        features.append("network_egress")
    for feature in features:
        if await gate.check(ctx.workspace_id, feature):
            continue
        await _audit_entitlement_denied(engine, ctx, feature=feature)
        raise ApiError(
            403,
            "entitlement_denied",
            f"this workspace's plan does not permit {feature.replace('_', ' ')}",
        )


async def _audit_entitlement_denied(
    engine: AsyncEngine,
    ctx: WorkspaceContext,
    *,
    feature: str,
) -> None:
    """Record one `entitlement.denied` row for a refused admission.

    In its own short transaction so the row commits even though the caller's
    publish/run transaction rolls back on the 403 (mirrors
    `policies_api._audit_denied`).
    """
    async with engine.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="entitlement.denied",
            target_type="flow",
            outcome="denied",
            metadata={"feature": feature},
        )


def _pinned_agent_ids(
    definition: FlowDefinition, registry: PluginRegistry
) -> list[tuple[str, str]]:
    """`(node_id, agent_id)` for every standalone agent this flow references.

    Two kinds, both fatal at run time and therefore both gated here:

    - an `ai_root` node's own `agent_id` — a crew's lead, or a pipeline's Agent
      step (`tamtree.agent_step`). Keyed on the manifest kind and the param,
      never the node type, so a new agent-carrying node is pinned and re-checked
      at publish without touching this;
    - a crew member's `agent_id`. Members live in the lead's `members`
      param because crew composition is per-flow (decision 1), so they are
      invisible to a walk over node params alone — which is exactly how a crew
      with a dangling member agent used to save, publish, and then die in
      `_resolve_member_agents` at run time. The member's reference is anchored to
      the lead node: members are an editor-side projection of that node,
      so the lead is the only real node an editor could chip.
    """
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}
    ids: list[tuple[str, str]] = []
    for node in definition.nodes:
        manifest = manifests.get(node.type)
        if manifest is None or manifest.kind != "ai_root":
            continue
        raw = node.params.get("agent_id")
        if raw:
            ids.append((node.id, str(raw)))
        members = node.params.get("members")
        if not isinstance(members, list):
            continue
        for member in members:
            if isinstance(member, dict) and member.get("agent_id"):
                ids.append((node.id, str(member["agent_id"])))
    return ids


async def _check_agent_attachment(
    conn: AsyncConnection, definition: FlowDefinition, registry: PluginRegistry
) -> None:
    """A flow's standalone agent references (P-AGENTS) — a crew's lead, its
    members, or a pipeline's Agent step: each must exist in this workspace with
    a published active version. RLS keeps foreign-workspace ids invisible
    (surface as not-found). Re-checked at publish so an agent deleted after
    draft-save can't ship.

    The refusal now carries the taxonomy. `resource.agent_unresolvable` is
    the code a *run* dies with on the same reference, node coordinates let the
    editor open on the offending node, and every unresolvable reference is
    collected so one save reports the whole list. The HTTP status and envelope
    code are unchanged (409 `conflict`) — the shape clients already handle — and
    the `active_version_id` predicate stays this transaction's own SQL rather
    than a `resolve_agent` call, because RLS inside the caller's workspace scope
    is what makes a foreign agent invisible here. It matches the resolver's
    `_HEAD_SQL` join condition, which is the invariant that must not drift.
    """
    references = _pinned_agent_ids(definition, registry)
    if not references:
        return
    for _, agent_id in references:
        try:
            uuid.UUID(agent_id)
        except ValueError as error:
            raise ApiError(422, "validation_error", f"invalid agent id {agent_id!r}") from error
    rows = (
        await conn.execute(
            text(
                "SELECT id FROM agents WHERE id = ANY(CAST(:ids AS uuid[]))"
                " AND active_version_id IS NOT NULL"
            ),
            {"ids": [agent_id for _, agent_id in references]},
        )
    ).all()
    found = {str(row.id) for row in rows}
    unresolvable = [
        unresolvable_agent(agent_id, node_id=node_id).error
        for node_id, agent_id in dict.fromkeys(references)
        if agent_id not in found
    ]
    if unresolvable:
        raise FlowValidationApiError(
            [
                ValidationIssue(
                    error.message, node_id=error.node_id, code=error.code, field=error.field
                )
                for error in unresolvable
            ],
            status=409,
            code="conflict",
            message=unresolvable[0].message,
        )


async def _check_skill_attachments(
    conn: AsyncConnection, definition: FlowDefinition, registry: PluginRegistry
) -> None:
    """Validate a flow's Agent-root attachments before it is saved or
    published: pinned skill versions must be `scan_status=clean` — `pending`
    blocks attach, `quarantined` rejects with 409 — and a referenced
    standalone `agent_id` must exist (P-AGENTS); and a Code node's egress must
    fit inside the workspace policy. Runs inside the caller's
    workspace-scoped transaction so RLS keeps foreign rows invisible (they
    surface as not-found). Named for its original skill role; it is the single
    gate every flow create/update/publish/test-run already calls, which is why
    the egress check belongs here rather than at four call sites free to drift
    apart."""
    # Function-level import: attach_checks imports ApiError from this module,
    # so importing it at call time (not module load) avoids the cycle.
    from tamtree_server.platform.attach_checks import check_skill_versions

    await check_skill_versions(conn, _pinned_skill_versions(definition, registry))
    await _check_agent_attachment(conn, definition, registry)
    await _check_app_attachment(conn, definition)
    await _check_code_egress(conn, definition)
    await _check_code_packages(conn, definition)


async def _check_app_attachment(conn: AsyncConnection, definition: FlowDefinition) -> None:
    """An App node's `app@version#entrypoint` must resolve here, now.

    The pin is the node's whole point — it is what stops a merge to the App's
    repo from changing a live flow — so it is also the thing most likely to go
    stale: an App deleted, a version that never existed, an entrypoint renamed
    in v4 by an author looking at v4. Every one of those is silent until the
    step runs, and a run is the worst place to learn it. Checked in the caller's
    workspace-scoped transaction, so another tenant's App is not "wrong
    version", it is not found (RLS).

    **`pending` and `building` are allowed through.** Publish an App, wire the
    node, publish the flow is the ordinary order of work, and Pipeline B takes a
    minute; refusing a version that is still building would make the obvious
    sequence the wrong one. `failed` is refused, because that version is never
    going to run and the author is the only one who can fix it.
    """
    app_nodes = [node for node in definition.nodes if node.type == _APP_NODE_TYPE]
    if not app_nodes:
        return  # the common case: don't pay for the query
    pins: list[tuple[str, str, int, str]] = []
    for node in app_nodes:
        app_id = str(node.params.get("app_id") or "").strip()
        raw_version = str(node.params.get("app_version") or "").strip()
        entrypoint = str(node.params.get("entrypoint") or "").strip()
        if not app_id or not raw_version or not entrypoint:
            raise ApiError(
                422,
                "validation_error",
                f"{node.id}: an App step needs an App, a version and an entrypoint",
            )
        try:
            uuid.UUID(app_id)
        except ValueError as error:
            raise ApiError(422, "validation_error", f"{node.id}: invalid App id") from error
        if not raw_version.isdigit() or int(raw_version) < 1:
            raise ApiError(
                422,
                "validation_error",
                f"{node.id}: {raw_version!r} is not an App version — versions are whole "
                "numbers counting from 1",
            )
        pins.append((node.id, app_id, int(raw_version), entrypoint))
    rows = (
        await conn.execute(
            text(
                "SELECT app_id, version, entrypoints, status FROM app_versions"
                " WHERE app_id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": [app_id for _, app_id, _, _ in pins]},
        )
    ).all()
    versions = {(str(row.app_id), int(row.version)): row for row in rows}
    known_apps = {app_id for app_id, _ in versions}
    for node_id, app_id, version, entrypoint in pins:
        row = versions.get((app_id, version))
        if row is None:
            # An App with no versions at all and an App that is not here read
            # the same way from this query, so say which: "you have not
            # published it yet" and "it is gone" are different problems.
            missing = (
                f"version {version} of that App has not been published"
                if app_id in known_apps
                else "that App doesn't exist in this workspace"
            )
            raise ApiError(422, "validation_error", f"{node_id}: {missing}")
        if row.status == APP_VERSION_FAILED:
            raise ApiError(
                422,
                "validation_error",
                f"{node_id}: version {version} of that App failed to build, so it can "
                "never run — publish a new version",
            )
        entrypoints = list(row.entrypoints or [])
        if entrypoint not in entrypoints:
            offered = ", ".join(entrypoints)
            raise ApiError(
                422,
                "validation_error",
                f"{node_id}: version {version} has no entrypoint {entrypoint!r} — "
                f"it offers: {offered}",
            )


async def _check_code_packages(conn: AsyncConnection, definition: FlowDefinition) -> None:
    """Validate each Code node's declared packages.

    Validation only — ensuring the `code_package_sets` rows and dispatching
    resolution happens after the definition is written, in `sync_code_packages`,
    so a save that is going to fail validation never creates a set."""
    from tamtree_server.code.packages import node_package_sets

    try:
        node_package_sets(definition)
    except ValueError as error:
        raise ApiError(422, "validation_error", str(error)) from error


async def _check_code_egress(conn: AsyncConnection, definition: FlowDefinition) -> None:
    """A Code node may only ask for egress the workspace policy permits.

    Checked at save time so the person who can fix it hears about it while they
    are looking at the step. The runtime independently enforces whatever level a
    node declares; this bounds what may be declared in the first place."""
    from tamtree_nodes.code import build_hosts, resolve_network_level

    from tamtree_server.code.egress import PolicyViolation, check_egress, load_policy

    code_nodes = [node for node in definition.nodes if node.type == "tamtree.code"]
    if not code_nodes:
        return  # the common case: don't pay for the query
    policy = await load_policy(conn)
    for node in code_nodes:
        try:
            network = resolve_network_level(
                node.params.get("network"), node.params.get("allow_network")
            )
            check_egress(policy, network, build_hosts(node.params.get("network_hosts")))
        except (PolicyViolation, ValueError) as error:
            raise ApiError(422, "validation_error", f"{node.id}: {error}") from error


def _page_query(limit: int, cursor: str | None) -> tuple[int, str | None]:
    limit = max(1, min(limit, MAX_PAGE_LIMIT))
    if cursor is not None:
        try:
            uuid.UUID(cursor)
        except ValueError as error:
            raise ApiError(422, "validation_error", "invalid cursor") from error
    return limit, cursor


def _flow_out(row: Any) -> FlowOut:
    return FlowOut(
        id=str(row.id),
        name=row.name,
        flow_type=row.flow_type,
        version=row.version,
        task_queue=row.task_queue,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


_FLOW_SELECT = (
    "SELECT f.id, f.name, f.flow_type, f.task_queue, f.created_at, f.updated_at,"
    " COALESCE(v.version, 0) AS version"
    " FROM flows f LEFT JOIN flow_versions v ON v.id = f.active_version_id"
)


async def _fetch_flow(conn: AsyncConnection, flow_id: str) -> Any:
    row = (await conn.execute(text(f"{_FLOW_SELECT} WHERE f.id = :id"), {"id": flow_id})).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} not found")
    return row


async def _fetch_run_detail(deps: V1Deps, run_id: str) -> RunDetail:
    async with _tx(deps) as conn:
        row = (await conn.execute(text(f"{_RUN_SELECT} WHERE id = :id"), {"id": run_id})).first()
        if row is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")
        steps = (
            await conn.execute(
                text(
                    "SELECT step_index, node_id, node_type, status, output_ref,"
                    " duration_ms, error, variables, logs, findings, output_preview"
                    " FROM run_steps WHERE run_id = :id"
                    " ORDER BY step_index"
                ),
                {"id": run_id},
            )
        ).all()
    return RunDetail(
        run=_run_out(row),
        steps=[StepOut(**dict(step._mapping)) for step in steps],
    )


# -- flows ------------------------------------------------------------------


def require_scope(request: Request, context: WorkspaceContext | None, required: str) -> None:
    """An in-handler scope check, for a route whose declared scope covers its
    common case and one option needs more (`POST /flows` with `publish`)."""
    if context is None:  # injected mode — no key auth configured
        return
    from tamtree_server.auth.authz import current_authz

    current_authz(request, context).require(required)


@router.post("/flows", status_code=201, dependencies=[scope("draft:flows")])
async def create_flow(
    body: FlowCreate, request: Request, deps: DepsDep, context: V1AuthDep
) -> FlowOut:
    """Create a flow and publish version 1 through the promotion gate (via the
    shared `publishing.py` core). Ungated workspaces
    keep the historic behavior — create returns a runnable published flow;
    with gates the first version lands `pending_gate` and activates only when
    the gate passes.

    With `publish: false` the flow is created as a draft and
    nothing goes live — all `draft:flows` may do. Publishing on create still
    needs `write:flows` (which implies `draft:flows`, so existing keys pass)."""
    from tamtree_server.flows.draft_history import record_draft_revision
    from tamtree_server.flows.publishing import dispatch_promotion, stage_publish

    if body.publish:
        require_scope(request, context, "write:flows")
    await validate_definition_for_workspace(
        body.definition, deps.registry, engine=deps.db, workspace_id=deps.workspace_id
    )
    flow_id = str(uuid7())
    async with _tx(deps) as conn:
        try:
            await conn.execute(
                text(
                    "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                    " draft_definition)"
                    " VALUES (:id, :workspace_id, :name, :flow_type, :task_queue,"
                    " CAST(:definition AS jsonb))"
                ),
                {
                    "id": flow_id,
                    "workspace_id": deps.workspace_id,
                    "name": body.name,
                    "flow_type": body.definition.flow_type,
                    # Crews default to tq-crew so long-held segments never
                    # queue in front of two-second pipelines.
                    "task_queue": TQ_CREW if body.definition.flow_type == "crew" else "tq-default",
                    "definition": json.dumps(
                        body.definition.model_dump(mode="json", by_alias=True)
                    ),
                },
            )
        except IntegrityError as error:
            raise ApiError(
                409,
                "conflict",
                f"a workflow named {body.name!r} already exists in this workspace",
            ) from error
        if not body.publish:
            await _check_skill_attachments(conn, body.definition, deps.registry)
            await record_draft_revision(
                conn,
                workspace_id=deps.workspace_id,
                flow_id=flow_id,
                definition=body.definition.model_dump(mode="json", by_alias=True),
                source="api",
            )
            await record_audit(
                conn,
                _audit_ctx(deps, context),
                action="flow.create",
                target_type="flow",
                target_id=flow_id,
                metadata={"name": body.name, "published": False},
            )
            row = await _fetch_flow(conn, flow_id)
            return _flow_out(row)
        # Validates + attach-checks the draft (skill scans, agent refs) too.
        staged = await stage_publish(
            conn,
            ctx=_audit_ctx(deps, context),
            db=deps.db,
            registry=deps.registry,
            temporal=deps.temporal,
            workspace_id=deps.workspace_id,
            flow_id=flow_id,
        )
        row = await _fetch_flow(conn, flow_id)
    await dispatch_promotion(deps.temporal_system, staged)
    return _flow_out(row)


@router.get("/flows", dependencies=[scope("read:workspace", partial="handler")])
async def list_flows(
    deps: DepsDep,
    authz: V1AuthzDep,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
) -> FlowPage:
    from tamtree_server.auth.authz import folder_filter

    limit, cursor = _page_query(limit, cursor)
    scope_sql, params = folder_filter(authz, "read:workspace", "f.folder_id")
    where = f" WHERE {scope_sql}" + (" AND f.id > :cursor" if cursor else "")
    async with _tx(deps) as conn:
        rows = (
            await conn.execute(
                text(f"{_FLOW_SELECT}{where} AND f.owner_kind IS NULL ORDER BY f.id LIMIT :limit"),
                params | {"limit": limit} | ({"cursor": cursor} if cursor else {}),
            )
        ).all()
    return FlowPage(
        items=[_flow_out(row) for row in rows],
        next_cursor=str(rows[-1].id) if len(rows) == limit else None,
    )


@router.get("/node-types", dependencies=[scope("read:workspace", partial="shared")])
async def list_node_types(deps: DepsDep, q: str | None = None) -> NodeTypesOut:
    """The target's node registry for target-pinned validation: every
    registered node type and its current manifest `version`, minus any plugin
    this workspace has disabled (a pin on a disabled node would fail at run, so
    validate must see it as absent). `tamtree validate --against <url>` reads
    this to check a compiled flow's `type_version` pins + `apiVersion` before a
    push, without a studio round-trip.

    Workspace-scoped, because half the catalog now is: a declarative
    node is a row in the workspace's own `declarative_extensions`, and a flow
    validated against a target has to see it or every pin on one reads as "not
    installed on the target". Another tenant's nodes are invisible here.

    `?q=` keeps the types whose name, display name, category
    or description contains every word of it (case-insensitive), and each item
    carries a one-line summary — the catalog search an agent starts from."""
    from tamtree_server.plugins.api import disabled_plugins
    from tamtree_server.plugins.declarative import resolve_node_manifests

    disabled = await disabled_plugins(deps, deps.workspace_id)
    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=deps.workspace_id, engine=deps.db
    )
    node_plugins = deps.registry.node_plugins()
    words = (q or "").lower().split()
    items = [
        NodeTypeOut(
            type=name,
            version=manifest.version,
            display_name=manifest.display_name,
            summary=_first_line(manifest.description),
            category=manifest.category,
            kind=manifest.kind,
        )
        for name, manifest in sorted(manifests.items())
        if node_plugins.get(name) not in disabled
        and all(word in _node_haystack(name, manifest) for word in words)
    ]
    return NodeTypesOut(api_version=RESOURCE_API_VERSION, items=items)


def _first_line(text_: str) -> str | None:
    line = text_.strip().split("\n", 1)[0].strip()
    return line or None


def _node_haystack(name: str, manifest: NodeManifest) -> str:
    return " ".join((name, manifest.display_name, manifest.category, manifest.description)).lower()


@router.get("/flows/{flow_id}", dependencies=[scope("read:workspace")])
async def get_flow(flow_id: str, deps: DepsDep) -> FlowOut:
    async with _tx(deps) as conn:
        row = await _fetch_flow(conn, flow_id)
    return _flow_out(row)


@router.put("/flows/{flow_id}", dependencies=[scope("draft:flows")])
async def update_flow(
    flow_id: str,
    body: FlowUpdate,
    deps: DepsDep,
    context: V1AuthDep = None,
    authz: V1AuthzDep = None,
) -> FlowOut:
    """Save the flow's name and/or **draft** definition.
    A definition change no longer publishes — runs keep executing the active
    published version until `POST /flows/{id}/publish` promotes the draft
    through the gate."""
    if body.definition is not None:
        await validate_definition_for_workspace(
            body.definition, deps.registry, engine=deps.db, workspace_id=deps.workspace_id
        )
    async with _tx(deps) as conn:
        await _fetch_flow(conn, flow_id)
        if body.definition is not None:
            from tamtree_server.flows.refs import check_flow_references

            await check_flow_references(conn, authz, body.definition)
            await _check_skill_attachments(conn, body.definition, deps.registry)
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
        if body.definition is not None:
            from tamtree_server.flows.draft_history import check_draft_base, record_draft_revision

            if "base_revision_id" in body.model_fields_set:
                await check_draft_base(conn, flow_id, body.base_revision_id)
            # An API save is a draft write like any other — Draft history
            # keeps the draft it replaces, under its own source.
            await record_draft_revision(
                conn,
                workspace_id=deps.workspace_id,
                flow_id=flow_id,
                definition=body.definition.model_dump(mode="json", by_alias=True),
                source="api",
            )
            await conn.execute(
                text(
                    "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
                    " updated_at = now() WHERE id = :id"
                ),
                {
                    "definition": json.dumps(
                        body.definition.model_dump(mode="json", by_alias=True)
                    ),
                    "id": flow_id,
                },
            )
        # A draft save over a key is audited, like every key mutation.
        await record_audit(
            conn,
            _audit_ctx(deps, context),
            action="flow.draft_save",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "renamed": body.name is not None,
                "definition": body.definition is not None,
            },
        )
        row = await _fetch_flow(conn, flow_id)
    return _flow_out(row)


@router.post("/flows/{flow_id}/publish", dependencies=[scope("write:flows")])
async def publish_flow_v1(
    flow_id: str,
    deps: DepsDep,
    context: V1AuthDep,
    authz: V1AuthzDep,
    body: Annotated[FlowPublishIn | None, Body()] = None,
) -> FlowPublishOut:
    """Publish the draft as an immutable new version through the promotion
    gate (the same core as the studio publish). `published` means the
    version is live; `pending_gate` means its gate evals are running — poll
    `GET /flows/{id}` until `version` reflects the candidate (or it stays put
    because the gate blocked)."""
    from tamtree_server.flows.publishing import dispatch_promotion, stage_publish

    async with _tx(deps) as conn:
        staged = await stage_publish(
            conn,
            ctx=_audit_ctx(deps, context),
            db=deps.db,
            registry=deps.registry,
            temporal=deps.temporal,
            workspace_id=deps.workspace_id,
            flow_id=flow_id,
            note=body.note if body else None,
            authz=authz,
        )
        # Flow.publish, same action name as the studio row (the
        # carried note: /v1 publish was the one unaudited publish path).
        await record_audit(
            conn,
            _audit_ctx(deps, context),
            action="flow.publish",
            target_type="flow",
            target_id=flow_id,
            metadata={
                "version": staged.version,
                "gated": staged.status == "pending_gate",
                "surface": current_surface(),
            },
        )
    await dispatch_promotion(deps.temporal_system, staged)
    return FlowPublishOut(version=staged.version, status=staged.status)


@router.delete("/flows/{flow_id}", status_code=204, dependencies=[scope("write:flows")])
async def delete_flow(flow_id: str, deps: DepsDep, context: V1AuthDep = None) -> Response:
    async with _tx(deps) as conn:
        await conn.execute(
            text("UPDATE flows SET active_version_id = NULL WHERE id = :id"), {"id": flow_id}
        )
        result = await conn.execute(text("DELETE FROM flows WHERE id = :id"), {"id": flow_id})
        if result.rowcount == 0:
            raise ApiError(404, "not_found", f"flow {flow_id} not found")
        await record_audit(
            conn,
            _audit_ctx(deps, context),
            action="flow.delete",
            target_type="flow",
            target_id=flow_id,
        )
    return Response(status_code=204)


# -- runs ---------------------------------------------------------------------


async def _run_status(deps: V1Deps, run_id: str) -> str:
    async with _tx(deps) as conn:
        status = (
            await conn.execute(text("SELECT status FROM runs WHERE id = :id"), {"id": run_id})
        ).scalar_one()
    return str(status)


async def _wait_terminal(deps: V1Deps, run_id: str, timeout_ms: int) -> bool:
    """Sync wait: check terminal in Postgres, then follow the event
    stream (its replay-from-0 closes the subscribe race by construction)."""
    if timeout_ms <= 0 or deps.events is None:
        return False
    try:
        async with asyncio.timeout(timeout_ms / 1000):
            if await _run_status(deps, run_id) in TERMINAL_STATUSES:
                return True
            async for _entry_id, event in deps.events.subscribe(run_id):
                if event.event in TERMINAL_EVENTS:
                    return True
    except TimeoutError:
        return False
    return await _run_status(deps, run_id) in TERMINAL_STATUSES


#: Caps on a run's caller-supplied correlation data.
RUN_METADATA_MAX_KEYS = 32
RUN_METADATA_MAX_BYTES = 4096
RUN_METADATA_MAX_KEY_LEN = 64
RUN_METADATA_MAX_VALUE_LEN = 512
RUN_END_USER_REF_MAX = 256
#: The `end_user_identities.channel` an API caller's `end_user_ref` lives on.
API_END_USER_CHANNEL = "api"


def _metadata_error(message: str) -> PydanticCustomError:
    """A cap refusal carrying only its message. A bare `ValueError` puts the
    exception object in the error's `ctx`, which the 422 envelope cannot
    serialize, so a refusal would surface as a 500."""
    return PydanticCustomError("metadata_limit", message)


class RunFlowIn(BaseModel):
    """Optional run body: `input` is the payload the flow's trigger node
    receives, exactly as the webhook ingress and the MCP `run_flow` tool stage
    theirs (one item on `main`, the object as its `json`).

    Wrapped rather than posted bare so the body has somewhere to grow, and
    `extra="forbid"` so a caller who posts their payload *unwrapped* is told to
    wrap it. Ignoring the extra keys instead would start the run with an empty
    trigger and report success, which is the failure this endpoint had before:
    the body was read by nobody at all.
    """

    model_config = ConfigDict(extra="forbid")

    input: dict[str, Any] | None = None
    #: The caller's own correlation keys (`{"customer_id":
    #: "c_42"}`), stored on the run and filterable on `GET /v1/runs`. String
    #: values only: a query-string filter can only say a string, so a stored
    #: `42` could never be matched exactly. Capped — it is tenant-supplied and
    #: indexed.
    metadata: dict[str, str] | None = None
    #: An opaque id from the app's own user table. Resolved to
    #: an `end_users` row (channel `api`), so it can later be merged with the
    #: same person's widget identity. Does **not** make the run untrusted
    #: An app that needs a person to confirm a side effect puts
    #: an Approval step in the flow.
    end_user_ref: str | None = Field(default=None, min_length=1, max_length=RUN_END_USER_REF_MAX)
    #: Tamtree MCP: `false` returns the accepted run (202) at once instead
    #: of waiting up to the flow's `sync_timeout_ms`. A run that renders for
    #: half an hour and then waits days on an approval has nothing to wait for;
    #: the caller polls `GET /runs/{id}`.
    wait: bool = True

    @field_validator("metadata")
    @classmethod
    def _cap_metadata(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        if len(value) > RUN_METADATA_MAX_KEYS:
            raise _metadata_error(
                f"metadata can hold at most {RUN_METADATA_MAX_KEYS} keys (got {len(value)})"
            )
        for key, item in value.items():
            if not key or len(key) > RUN_METADATA_MAX_KEY_LEN:
                raise _metadata_error(
                    f"metadata keys must be 1-{RUN_METADATA_MAX_KEY_LEN} characters ({key!r})"
                )
            if len(item) > RUN_METADATA_MAX_VALUE_LEN:
                raise _metadata_error(
                    f"metadata value for {key!r} is longer than"
                    f" {RUN_METADATA_MAX_VALUE_LEN} characters"
                )
        size = len(json.dumps(value, separators=(",", ":")).encode())
        if size > RUN_METADATA_MAX_BYTES:
            raise _metadata_error(
                f"metadata is {size} bytes serialized; the limit is {RUN_METADATA_MAX_BYTES}"
            )
        return value


@router.post("/flows/{flow_id}/run", dependencies=[scope("run:flow")])
async def run_flow(
    flow_id: str,
    request: Request,
    response: Response,
    deps: DepsDep,
    context: V1AuthDep,
    body: RunFlowIn | None = None,
) -> RunDetail:
    """Start a run, optionally with a trigger payload. Waits up to the flow's
    `sync_timeout_ms` for a terminal status (200), else returns the accepted run
    (202). An `Idempotency-Key` replay returns the original run without starting
    a new one."""
    idempotency_key = request.headers.get("Idempotency-Key")
    payload = body.input if body is not None else None
    run_metadata = body.metadata if body is not None else None
    end_user_ref = body.end_user_ref if body is not None else None
    if payload is not None and deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    async with _tx(deps) as conn:
        flow = (
            await conn.execute(
                text(
                    "SELECT f.id, f.flow_type, f.task_queue, f.sync_timeout_ms, v.version,"
                    " v.definition"
                    " FROM flows f LEFT JOIN flow_versions v ON v.id = f.active_version_id"
                    " WHERE f.id = :id"
                ),
                {"id": flow_id},
            )
        ).first()
        if flow is None:
            raise ApiError(404, "not_found", f"flow {flow_id} not found")
        if flow.flow_type == "crew":
            raise ApiError(
                409,
                "conflict",
                "crew flows run through conversations, not the run endpoint;"
                " start a conversation on this flow instead",
            )
        if flow.version is None:
            raise ApiError(409, "conflict", f"flow {flow_id} has no published version")
        if idempotency_key is not None:
            existing = (
                await conn.execute(
                    text("SELECT id FROM runs WHERE idempotency_key = :key"),
                    {"key": idempotency_key},
                )
            ).first()
            if existing is not None:  # replay returns the original run
                return await _fetch_run_detail(deps, str(existing.id))
        # Issues batch 2 #1: a child flow with no published version would only
        # fail inside the engine, after the run row exists — refuse up front.
        missing = await unpublished_child_flows(conn, flow.definition)
        if missing:
            message, detail = unpublished_children_message(missing)
            raise ApiError(409, "conflict", message, detail=detail)
        await check_budget(conn, deps.workspace_id)  # 402 before the INSERT
    end_user_id: str | None = None
    if end_user_ref is not None:
        # Call-time import: `endusers_api` imports this module.
        from tamtree_server.workspaces.endusers_api import resolve_end_user

        # Its own transaction, so a get-or-create that commits is never undone
        # by a 429 on the run INSERT, and its UNIQUE race cannot be mistaken
        # for the idempotency-key race handled below.
        async with _tx(deps) as conn:
            end_user_id = await resolve_end_user(
                conn, deps.workspace_id, channel=API_END_USER_CHANNEL, external_id=end_user_ref
            )
    run_id = str(uuid7())
    # Staged before the INSERT so the row never points at an object that is not
    # there yet; the engine reads this key when it runs the trigger node. An
    # idempotent replay returned above, so this cannot double-write.
    input_ref: str | None = None
    if payload is not None and deps.object_store is not None:
        input_ref = trigger_input_key(deps.workspace_id, run_id)
        await deps.object_store.put_json(input_ref, {"main": [{"json": payload}]})
    try:
        async with _tx(deps) as conn:
            # 429 in the INSERT's own transaction (advisory-lock exact).
            await check_concurrency(conn, deps.workspace_id)
            # Run trigger, atomic with the run row (an idempotent
            # replay returns above and never re-audits the fire).
            await admit_run(
                conn,
                NewRun(
                    id=run_id,
                    workspace_id=deps.workspace_id,
                    flow_id=flow_id,
                    flow_version=int(flow.version),
                    trigger_type="api",
                    idempotency_key=idempotency_key,
                    input_ref=input_ref,
                    metadata=run_metadata,
                    end_user_id=end_user_id,
                ),
                audit=RunAudit(
                    ctx=_audit_ctx(deps, context), metadata={"surface": current_surface()}
                ),
            )
    except IntegrityError as error:  # lost the (workspace, key) race: replay
        if idempotency_key is None:
            raise ApiError(409, "conflict", "run conflicts with an existing run") from error
        async with _tx(deps) as conn:
            existing = (
                await conn.execute(
                    text("SELECT id FROM runs WHERE idempotency_key = :key"),
                    {"key": idempotency_key},
                )
            ).first()
        if existing is None:
            raise ApiError(409, "conflict", "run conflicts with an existing run") from error
        return await _fetch_run_detail(deps, str(existing.id))

    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    await start_run(
        deps.temporal,
        PipelineWorkflow.run,
        RunInput(
            run_id=run_id,
            flow_id=flow_id,
            flow_version=int(flow.version),
            workspace_id=deps.workspace_id,
        ),
        run_id=run_id,
        task_queue=str(flow.task_queue),
    )

    wait = body.wait if body is not None else True
    finished = wait and await _wait_terminal(deps, run_id, int(flow.sync_timeout_ms))
    if not finished:
        response.status_code = 202
    return await _fetch_run_detail(deps, run_id)


#: The `run_status` enum's members. A value outside this set would fail the
#: cast anyway; checking first turns a 500 into a 422 that names the typo.
RUN_STATUSES = frozenset(
    {"queued", "running", "succeeded", "failed", "cancelled", "awaiting_human"}
)

#: `GET /v1/runs?metadata.<key>=<value>` — the query-param prefix.
_METADATA_FILTER_PREFIX = "metadata."


def _scope_runs(authz: "Authz | None", where: list[str], params: dict[str, Any]) -> None:
    """authz: narrow a `/v1` run listing to the key's projects (`run_filter`)."""
    from tamtree_server.system_flows.runs import run_filter

    clause, scope_params = run_filter(authz, "runs.flow_id")
    where.append(clause)
    params.update(scope_params)


def run_list_predicates(
    alias: str, *, flow_id: str | None, statuses: list[str]
) -> tuple[list[str], dict[str, Any]]:
    """The run-list filters both the studio executions list and `/v1` take,
    as SQL predicates over `runs` (`alias` is its name in the caller's FROM).
    Each one only narrows. `statuses` are ORed; the predicates are ANDed.
    Ordering, cursors and time bounds differ per surface and stay with the
    caller (lifted from the studio list rather than copied)."""
    p = f"{alias}." if alias else ""
    where: list[str] = []
    params: dict[str, Any] = {}
    if flow_id is not None:
        try:
            uuid.UUID(flow_id)
        except ValueError as error:
            raise ApiError(422, "validation_error", "invalid flow_id") from error
        where.append(f"{p}flow_id = :flow_id")
        params["flow_id"] = flow_id
    wanted = [value.strip() for value in statuses if value.strip()]
    unknown = sorted(set(wanted) - RUN_STATUSES)
    if unknown:
        raise ApiError(422, "validation_error", f"unknown status: {', '.join(unknown)}")
    if wanted:
        where.append(f"{p}status = ANY(CAST(:statuses AS run_status[]))")
        params["statuses"] = wanted
    return where, params


def _metadata_filter(request: Request) -> dict[str, str]:
    """`metadata.<key>=<value>` pairs: exact string matches, no operators, no
    nesting. The key is everything after the first dot, so it may contain dots.
    One value per key, since a run holds only one."""
    wanted: dict[str, str] = {}
    for name, value in request.query_params.multi_items():
        if not name.startswith(_METADATA_FILTER_PREFIX):
            continue
        key = name[len(_METADATA_FILTER_PREFIX) :]
        if not key:
            raise ApiError(422, "validation_error", "metadata filter needs a key: metadata.<key>")
        if key in wanted:
            raise ApiError(422, "validation_error", f"metadata.{key} was given more than once")
        wanted[key] = value
    return wanted


async def _correlation_predicates(
    conn: AsyncConnection,
    request: Request,
    *,
    end_user_id: str | None,
    end_user_ref: str | None,
) -> tuple[list[str], dict[str, Any]] | None:
    """The caller-correlation filters `GET /v1/runs` and `GET /v1/approvals`
    share: `metadata.<key>=<value>` and the end user, by
    id or by the app's own ref. `None` when no run can match — an
    `end_user_ref` never seen — so the caller answers with an empty page
    rather than a 404."""
    where: list[str] = []
    params: dict[str, Any] = {}
    wanted_metadata = _metadata_filter(request)
    if wanted_metadata:
        # One containment probe for every pair: `jsonb_path_ops` GIN serves it.
        where.append("runs.metadata @> CAST(:metadata AS jsonb)")
        params["metadata"] = json.dumps(wanted_metadata)
    if end_user_id is not None and end_user_ref is not None:
        raise ApiError(422, "validation_error", "pass end_user_id or end_user_ref, not both")
    if end_user_id is not None:
        try:
            uuid.UUID(end_user_id)
        except ValueError as error:
            raise ApiError(422, "validation_error", "invalid end_user_id") from error
        params["end_user"] = end_user_id
    elif end_user_ref is not None:
        resolved = (
            await conn.execute(
                text(
                    "SELECT end_user_id FROM end_user_identities"
                    " WHERE channel = :channel AND external_id = :ref"
                ),
                {"channel": API_END_USER_CHANNEL, "ref": end_user_ref},
            )
        ).scalar_one_or_none()
        if resolved is None:
            return None
        params["end_user"] = str(resolved)
    if "end_user" in params:
        # Matches what `RunOut.end_user_id` reports: the run's own end user,
        # else (a chat run) its conversation's.
        where.append(
            "(runs.end_user_id = :end_user OR runs.conversation_id IN"
            " (SELECT c.id FROM conversations c WHERE c.end_user_id = :end_user))"
        )
    return where, params


def _as_utc(value: datetime) -> datetime:
    """A bound without an offset is read as UTC, not the server's zone."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


@router.get("/runs", dependencies=[scope("read:runs", partial="handler")])
async def list_runs(
    request: Request,
    deps: DepsDep,
    authz: V1AuthzDep,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    flow_id: str | None = None,
    status: Annotated[list[str] | None, Query()] = None,
    since: datetime | None = None,
    until: datetime | None = None,
    end_user_id: str | None = None,
    end_user_ref: str | None = None,
) -> RunPage:
    """The workspace's runs, oldest first, cursor-paged (never offsets: the
    list grows under you, and a uuid7 cursor stays stable across an insert).

    Filters, all ANDed and all narrowing: `flow_id`; `status`
    (repeat it, or comma-separate, to OR values); `since`/`until` (ISO-8601,
    inclusive, on `created_at`; no offset means UTC); `metadata.<key>=<value>`
    (exact match on what `POST …/run` stored); and `end_user_id`, or the
    app's own `end_user_ref`. An `end_user_ref` never seen gives an empty page,
    not a 404."""
    limit, cursor = _page_query(limit, cursor)
    where, params = run_list_predicates(
        "runs",
        flow_id=flow_id,
        statuses=[part for value in status or [] for part in value.split(",")],
    )
    params["limit"] = limit
    _scope_runs(authz, where, params)
    if since is not None:
        where.append("runs.created_at >= :since")
        params["since"] = _as_utc(since)
    if until is not None:
        where.append("runs.created_at <= :until")
        params["until"] = _as_utc(until)
    if cursor:
        where.append("runs.id > :cursor")
        params["cursor"] = cursor
    async with _tx(deps) as conn:
        correlation = await _correlation_predicates(
            conn, request, end_user_id=end_user_id, end_user_ref=end_user_ref
        )
        if correlation is None:
            return RunPage(items=[], next_cursor=None)
        where += correlation[0]
        params |= correlation[1]
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        rows = (
            await conn.execute(text(f"{_RUN_SELECT}{clause} ORDER BY runs.id LIMIT :limit"), params)
        ).all()
    return RunPage(
        items=[_run_out(row) for row in rows],
        next_cursor=str(rows[-1].id) if len(rows) == limit else None,
    )


@router.get("/runs/{run_id}", dependencies=[scope("read:runs")])
async def get_run(run_id: str, deps: DepsDep) -> RunOut:
    detail = await _fetch_run_detail(deps, run_id)
    return detail.run


@router.get("/runs/{run_id}/steps", dependencies=[scope("read:runs")])
async def get_run_steps(run_id: str, deps: DepsDep) -> StepPage:
    detail = await _fetch_run_detail(deps, run_id)
    return StepPage(items=detail.steps, next_cursor=None)


async def read_run_output(deps: V1Deps, run_id: str) -> RunOutputOut:
    """Shared by `/v1` and the studio's `/api/runs/{id}/output` (Engine API
    Lifted, not duplicated, the way). `deps.workspace_id` scopes
    it; a run outside that workspace 404s."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    async with _tx(deps) as conn:
        row = (
            await conn.execute(
                text("SELECT output_ref FROM runs WHERE id = :run AND workspace_id = :ws"),
                {"run": run_id, "ws": deps.workspace_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"run {run_id} not found")
    ports: dict[str, list[dict[str, Any]]] = {}
    if row.output_ref:
        payload = await deps.object_store.get_json(str(row.output_ref))
        if isinstance(payload, dict):
            ports = payload
    return RunOutputOut(output_ref=row.output_ref, ports=ports)


EVENTS_DEFAULT_LIMIT = 200
EVENTS_MAX_LIMIT = 500


async def read_run_events(
    deps: V1Deps, run_id: str, *, after_seq: int, types: str | None, limit: int
) -> list[RunEventOut]:
    """The run's persisted trace, in `seq` order — shared by `/v1` and the
    studio's `/api/runs/{id}/events`.

    This is what makes a finished run's story survive — the live Redis stream
    (`…/stream`) expires 24 h after the run ends, this does not (until the
    workspace's retention window). `types` is a comma-separated filter over the
     discriminator; `after_seq` is the cursor. `limit` is clamped here.

    Every query carries the `created_at >=` bound partition pruning needs: the
    run's own `created_at`, minus a day of slack for a run that crossed
    midnight on a month boundary.
    """
    limit = max(1, min(limit, EVENTS_MAX_LIMIT))
    wanted = [kind.strip() for kind in (types or "").split(",") if kind.strip()]
    params: dict[str, Any] = {
        "id": run_id,
        "ws": deps.workspace_id,
        "after_seq": after_seq,
        "limit": limit,
    }
    where = [
        "run_id = :id",
        "workspace_id = :ws",
        "created_at >= :floor",
        "seq > :after_seq",
    ]
    if wanted:
        where.append("event = ANY(:types)")
        params["types"] = wanted
    async with _tx(deps) as conn:
        run = (
            await conn.execute(
                text("SELECT created_at FROM runs WHERE id = :id AND workspace_id = :ws"),
                {"id": run_id, "ws": deps.workspace_id},
            )
        ).first()
        if run is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")
        params["floor"] = run.created_at - timedelta(days=1)
        rows = (
            await conn.execute(
                text(
                    "SELECT seq, event, member, iteration, step_id, created_at, payload"
                    f" FROM run_events WHERE {' AND '.join(where)}"
                    " ORDER BY seq LIMIT :limit"
                ),
                params,
            )
        ).all()
    return [RunEventOut(**dict(row._mapping)) for row in rows]


@router.get("/runs/{run_id}/output", dependencies=[scope("read:runs")])
async def get_run_output(run_id: str, deps: DepsDep) -> RunOutputOut:
    """The run's assembled output, `{output_ref, ports}`.
    `{"output_ref": null, "ports": {}}` (200) while the run is going, when it
    failed, or when it wrote nothing — absence of output is not absence of a
    run."""
    return await read_run_output(deps, run_id)


# Capture-only trace fields `/v1` never returns (see `get_run_events`).
_V1_HIDDEN_FIELDS = frozenset({"payload_ref", "arguments", "result_ref"})


@router.get("/runs/{run_id}/events", dependencies=[scope("read:runs")])
async def get_run_events(
    run_id: str,
    deps: DepsDep,
    after_seq: int = 0,
    types: str | None = None,
    limit: int = EVENTS_DEFAULT_LIMIT,
    cursor: str | None = None,
) -> RunEventV1Page:
    """The persisted twin of `…/stream` — how an app rebuilds a
    finished run's trace, `awaiting_human` payload included, without having
    held a stream open. `cursor` (a previous page's `next_cursor`) wins over
    `after_seq`; `types` is a comma-separated event filter.

    `token` events are absent (never persisted). Captured LLM
    prompt/response bodies are unreachable from `/v1` at any `seq`: they live
    behind the studio's capture setting, and the object key that points at
    one (`payload_ref`) is stripped here rather than handed to a client that
    has no route to resolve it. The same goes for what capture adds to the tool
    rows: a tool call's `arguments` follow the
    prompt rule, and a whole result's `result_ref` is another such key."""
    if cursor is not None:
        try:
            after_seq = int(cursor)
        except ValueError as error:
            raise ApiError(422, "validation_error", "invalid cursor") from error
    events = await read_run_events(deps, run_id, after_seq=after_seq, types=types, limit=limit)
    items = [
        event.model_copy(
            update={
                "payload": {k: v for k, v in event.payload.items() if k not in _V1_HIDDEN_FIELDS}
            }
        )
        for event in events
    ]
    full = len(items) == max(1, min(limit, EVENTS_MAX_LIMIT))
    return RunEventV1Page(items=items, next_cursor=str(items[-1].seq) if full and items else None)


@router.get(
    "/runs/{run_id}/stream",
    dependencies=[scope("read:runs")],
    response_class=StreamingResponse,
)
async def stream_run(run_id: str, request: Request, deps: DepsDep) -> Response:
    """The run lifecycle stream as Server-Sent Events for an external client
    — the same stream the studio consumes, now on the public `/v1`
    surface so integrations get pushed think/act/observe/token/…→`run_complete`
    frames instead of polling `GET …/runs/{id}`.

    `Last-Event-ID` (header or `?after=`) replays from exactly that stream
    position; `?tokens=false` omits the best-effort live token deltas (and their
    pub/sub channel). Replayed lifecycle events never carry tokens. The
    stream ends after the terminal event; a run already finished at connect ends
    after a short grace if its stream has expired (fall back to `GET …/steps`).
    The concurrency permit taken in `_v1_auth` is held for the connection's
    lifetime, so a long-lived stream counts against the key's `max_concurrency`."""
    async with _tx(deps) as conn:  # workspace-scoped: a cross-workspace run 404s
        row = (
            await conn.execute(text("SELECT status FROM runs WHERE id = :id"), {"id": run_id})
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"run {run_id} not found")
    if deps.events is None:
        raise ApiError(500, "internal", "event stream is unavailable")
    last_event_id = request.headers.get("Last-Event-ID") or request.query_params.get("after")
    include_tokens = request.query_params.get("tokens", "true").lower() != "false"
    return StreamingResponse(
        run_sse_frames(
            deps.events,
            run_id,
            last_event_id=last_event_id,
            terminal_at_connect=str(row.status) in TERMINAL_STATUSES,
            include_tokens=include_tokens,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# -- replay --------------------------------------------------------


class ReplayIn(BaseModel):
    """Replay a run from one node: `from_step` is the node id to re-execute."""

    from_step: str


async def _load_run_definition(deps: V1Deps, run_id: str, flow_id: str, flow_version: int) -> Any:
    """The definition a finished run executed — a published version from
    `flow_versions`, or (for a draft/replay run, `flow_version == 0`) the
    snapshot stored alongside that run, exactly as the engine loads it."""
    if flow_version == 0:
        if deps.object_store is None:
            raise ApiError(500, "internal", "object store is unavailable")
        doc = await deps.object_store.get_json(draft_definition_key(deps.workspace_id, run_id))
        if doc is None:
            raise ApiError(409, "conflict", f"run {run_id} has no definition snapshot to replay")
        return FlowDefinition.model_validate(doc)
    async with _tx(deps) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT definition FROM flow_versions"
                    " WHERE flow_id = :flow_id AND version = :version"
                ),
                {"flow_id": flow_id, "version": flow_version},
            )
        ).first()
    if row is None:
        raise ApiError(
            409, "conflict", f"flow {flow_id} version {flow_version} is no longer stored"
        )
    return FlowDefinition.model_validate(row.definition)


@router.post("/runs/{run_id}/replay", dependencies=[scope("run:flow")])
async def replay_run(
    run_id: str, body: ReplayIn, response: Response, deps: DepsDep, context: V1AuthDep
) -> RunDetail:
    """Re-run an existing run from one node (partial execution over `/v1`).
    Every step feeding `from_step` is replayed from the *original* run's recorded
    output as a pinned input — so it does not re-execute — while `from_step` and
    everything downstream run fresh. The replay is a brand-new run carrying a
    definition snapshot (`flow_version = 0`, the same shape as an editor
    test-run); the original run is never mutated. Returns 202 with the new run;
    follow it on `GET /v1/runs/{id}/stream`.

    422 if `from_step` is not in the flow, or an upstream step it depends on has
    no recorded output in the original run (nothing to pin — you can only replay
    from a node whose inputs were actually produced)."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")

    async with _tx(deps) as conn:
        orig = (
            await conn.execute(
                text(
                    "SELECT r.flow_id, r.flow_version, f.flow_type, f.task_queue"
                    " FROM runs r JOIN flows f ON f.id = r.flow_id WHERE r.id = :id"
                ),
                {"id": run_id},
            )
        ).first()
    if orig is None:
        raise ApiError(404, "not_found", f"run {run_id} not found")
    if orig.flow_type == "crew":
        raise ApiError(409, "conflict", "crew runs replay through conversations, not this endpoint")

    definition = await _load_run_definition(deps, run_id, str(orig.flow_id), int(orig.flow_version))
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    if all(node.id != body.from_step for node in definition.nodes):
        raise ApiError(
            422, "validation_error", f"step {body.from_step!r} is not in this run's flow"
        )

    # The replay runs on the editor's path. Every step
    # outside `from_step` and its downstream takes the original run's recorded
    # output, every port intact (an If's `false` branch or a Switch case stays
    # the branch that fired), and `$vars` starts from the original's snapshot
    # rather than the defaults. The engine reads the recorded docs itself.
    async with _tx(deps) as conn:
        try:
            options, plan = await resolve_run_options(
                conn,
                deps.object_store,
                definition,
                manifests,
                flow_id=str(orig.flow_id),
                workspace_id=deps.workspace_id,
                start_node_id=body.from_step,
                scope="from",
                source_run_id=run_id,
            )
        except RunPlanError as error:
            raise ApiError(error.status, error.code, str(error)) from error
    included, _ = partial_run_nodes(definition, manifests, body.from_step)
    # A replay never re-executes upstream: a step feeding `from_step` with no
    # recorded output (and no pin) is refused, as it always was on `/v1`.
    missing = sorted(set(plan.executes) - included)
    if missing:
        raise ApiError(
            422,
            "validation_error",
            f"cannot replay from {body.from_step!r}: upstream steps have no recorded output",
            detail=[
                f"step {node_id!r} has no recorded output in run {run_id}" for node_id in missing
            ],
        )

    new_run_id = str(uuid7())
    snapshot_key = draft_definition_key(deps.workspace_id, new_run_id)
    await deps.object_store.put_json(
        snapshot_key, definition.model_dump(mode="json", by_alias=True)
    )
    await deps.object_store.put_json(
        run_options_key(deps.workspace_id, new_run_id),
        options.model_dump(mode="json", exclude_defaults=True),
    )
    async with _tx(deps) as conn:
        await check_budget(conn, deps.workspace_id)  # A replay spends real tokens
        await check_concurrency(conn, deps.workspace_id)  # Advisory-lock exact
        # A replay is a fresh run trigger; carry what it replays.
        await admit_run(
            conn,
            NewRun(
                id=new_run_id,
                workspace_id=deps.workspace_id,
                flow_id=str(orig.flow_id),
                flow_version=0,
                trigger_type="api",
                input_ref=snapshot_key,
                replay_of_run_id=run_id,
                replay_scope="from",
                replay_step=body.from_step,
            ),
            audit=RunAudit(
                ctx=_audit_ctx(deps, context),
                metadata={
                    "surface": current_surface(),
                    "replay_of": run_id,
                    "from_step": body.from_step,
                },
            ),
        )

    await start_run(
        deps.temporal,
        PipelineWorkflow.run,
        RunInput(
            run_id=new_run_id,
            flow_id=str(orig.flow_id),
            flow_version=0,
            workspace_id=deps.workspace_id,
        ),
        run_id=new_run_id,
        task_queue=str(orig.task_queue),
    )
    response.status_code = 202
    return await _fetch_run_detail(deps, new_run_id)


# -- conversations ----------------------------------------------------


class ConversationCreate(BaseModel):
    flow_id: str
    # Preview: bind the thread to a synthetic end user so its runs count
    # as untrusted-channel — the builder can exercise the approval gate
    # from the editor test chat exactly as a real customer channel would.
    # Off by default; real untrusted channels bind their own end
    # user. Making a run untrusted only *adds* the approval gate, never removes
    # one, so this is always safe to honour.
    simulate_untrusted: bool = False


class ConversationOut(BaseModel):
    id: str
    flow_id: str
    current_workflow_id: str | None
    created_at: datetime


class MessageIn(BaseModel):
    """A chat reply, or — for a run parked on an approval gate — an
    explicit decision (`content` doubles as the reject/respond message,
    `edited_args` substitutes the tool arguments for `edit`)."""

    content: str = ""
    decision: HumanDecision | None = None
    edited_args: dict[str, Any] | None = None
    client_message_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description=(
            "Your idempotency key for this message, unique within the conversation. A retry"
            " with the same key returns the first outcome instead of a second turn."
        ),
    )


class MessageAccepted(BaseModel):
    run_id: str


#: How routing handled a message (chat midturn message). An open set: clients
#: must tolerate values they don't know, because steering (design) adds one.
MESSAGE_DISPOSITION_DESCRIPTION = (
    "How the message was handled: `started` (it began a turn), `resumed` (it answered the"
    " turn waiting on it) or `queued` (it waits behind the turn still running, as a turn"
    " of its own, `run_id`). An open set — treat an unknown value like `queued`."
)


class ConversationMessageAccepted(MessageAccepted):
    """`run_id` is the run that answers the message — for a `queued` message,
    its own run, which starts when the turn in front of it ends."""

    message_id: str
    disposition: str = Field(description=MESSAGE_DISPOSITION_DESCRIPTION)


def _conversation_out(row: Any) -> ConversationOut:
    return ConversationOut(
        id=str(row.id),
        flow_id=str(row.flow_id),
        current_workflow_id=row.current_workflow_id,
        created_at=row.created_at,
    )


@router.post("/conversations", status_code=201, dependencies=[scope("run:flow", partial="handler")])
async def create_conversation(
    body: ConversationCreate, deps: DepsDep, authz: V1AuthzDep
) -> ConversationOut:
    """One durable chat thread on a crew flow (the conversation
    outlives every workflow it routes to)."""
    from tamtree_server.auth.authz import require_on, resolve_ref

    async with _tx(deps) as conn:
        flow = (
            await conn.execute(
                text("SELECT id, flow_type FROM flows f WHERE id = :id AND f.owner_kind IS NULL"),
                {"id": body.flow_id},
            )
        ).first()
        if flow is None:
            raise ApiError(404, "not_found", f"flow {body.flow_id} not found")
        require_on(authz, "run:flow", await resolve_ref(conn, "flow", body.flow_id))
        if flow.flow_type != "crew":
            raise ApiError(409, "conflict", "conversations require a crew flow")
        conversation_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO conversations (id, workspace_id, flow_id, preview_untrusted)"
                " VALUES (:id, :workspace_id, :flow_id, :preview_untrusted)"
            ),
            {
                "id": conversation_id,
                "workspace_id": deps.workspace_id,
                "flow_id": body.flow_id,
                "preview_untrusted": body.simulate_untrusted,
            },
        )
        row = (
            await conn.execute(
                text(
                    "SELECT id, flow_id, current_workflow_id, created_at"
                    " FROM conversations WHERE id = :id"
                ),
                {"id": conversation_id},
            )
        ).first()
    return _conversation_out(row)


@router.get("/conversations/{conversation_id}", dependencies=[scope("read:runs")])
async def get_conversation(conversation_id: str, deps: DepsDep) -> ConversationOut:
    async with _tx(deps) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT id, flow_id, current_workflow_id, created_at"
                    " FROM conversations WHERE id = :id"
                ),
                {"id": conversation_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"conversation {conversation_id} not found")
    return _conversation_out(row)


async def _publish_human_message(
    deps: V1Deps, run_id: str, message: HumanMessage, *, message_id: str | None = None
) -> None:
    """`human_message` on the lifecycle stream when a human replies."""
    if deps.events is None:
        return
    if message.decision is not None:
        payload = {
            "decision": message.decision,
            "message": message.content,
            "edited_args": message.edited_args,
        }
        content = json.dumps(payload)
    else:
        content = message.content
    if not content:
        return
    await deps.events.publish(
        HumanMessageEvent(
            run_id=run_id,
            seq=0,
            ts=datetime.now(UTC),
            content=content,
            message_id=message_id,
        ),
        workspace_id=deps.workspace_id,
    )


async def _admit_chat_run(
    conn: AsyncConnection,
    deps: V1Deps,
    row: Any,
    conversation_id: str,
    audit_ctx: "WorkspaceContext",
    *,
    surface: str,
) -> tuple[str, int]:
    """Gate and insert one chat turn's `queued` run row, and audit it as a
    trigger. Shared by a turn that starts now and one queued behind the
    running turn: both are new runs, so both pass the same gates. Returns the
    run id and the version it is pinned to."""
    # Studio's Try-it chat runs the *draft*, as the pipeline
    # editor's test-run does — published or not. The builder is testing
    # what the editor shows; running the published snapshot instead made every
    # edit after the first publish invisible to Try-it (an unpinned draft agent
    # follows its latest version, the published one stays pinned to the old).
    # The draft is snapshotted into the object store and run under the
    # `flow_version = 0` sentinel `CrewActivities._definition` already reads
    # (packages/engine/tamtree_engine/activities/crew.py). Scoped to
    # `surface == "studio"` only: a `/v1` API-key caller or a widget visitor
    # always targets the published crew — untested draft behaviour must never
    # run in response to traffic the builder isn't watching.
    version = row.version
    draft_snapshot = None
    if surface == "studio" and row.draft_definition:
        if deps.object_store is None:
            raise ApiError(500, "internal", "object store is unavailable")
        version = 0
        draft_snapshot = row.draft_definition
    elif version is None:
        if surface != "studio":
            raise ApiError(409, "conflict", f"flow {row.flow_id} has no published version")
        raise ApiError(409, "conflict", f"flow {row.flow_id} has no draft definition")
    # A new run is gated; input to a live workflow rides on (the
    # kill-switch cancels in-flight).: a queued turn is checked here, when
    # it is queued, so the caller hears 402 now rather than a silent cancel.
    await check_budget(conn, deps.workspace_id)
    # Same rule for the concurrent-run quota — this transaction also
    # carries the INSERT, so the advisory lock covers it. A queued run counts.
    await check_concurrency(conn, deps.workspace_id)
    run_id = str(uuid7())
    if draft_snapshot is not None:
        assert deps.object_store is not None
        await deps.object_store.put_json(
            draft_definition_key(deps.workspace_id, run_id), draft_snapshot
        )
    # Run trigger — only a message that *starts or queues* a run is a
    # trigger; input to a live workflow belongs to an already audited run.
    await admit_run(
        conn,
        NewRun(
            id=run_id,
            workspace_id=deps.workspace_id,
            flow_id=str(row.flow_id),
            flow_version=version,
            trigger_type="chat",
            conversation_id=conversation_id,
        ),
        audit=RunAudit(
            ctx=audit_ctx,
            target_type="conversation",
            target_id=conversation_id,
            metadata={"surface": surface},
        ),
    )
    return run_id, version


async def _offer_to_live_crew(
    deps: V1Deps, workflow_id: str, message: HumanMessage, message_id: str
) -> Literal["resumed", "busy", "gone"]:
    """Hand the message to the conversation's live workflow (design).

    The Update's id is the message id, so Temporal deduplicates a retried
    call. `resumed`: the parked crew took it. `busy`: the crew is mid-turn or
    closing (its validator said `CONVERSATION_BUSY`), or didn't answer within
    `UPDATE_TIMEOUT` — queue it. `gone`: the pointer was stale.

    Any other Update failure means a workflow without the handler, started
    before it shipped: it gets the `human_input` signal, as every workflow
    did before. If such a timeout was in fact accepted, the parked crew
    consumes the message on this run, and the advance retires the queued run
    as superseded — one extra cancelled run, never a lost or doubled message.
    """
    assert deps.temporal is not None
    handle = deps.temporal.get_workflow_handle(workflow_id)
    try:
        await handle.execute_update(
            SEND_HUMAN_INPUT_UPDATE, message, id=message_id, rpc_timeout=UPDATE_TIMEOUT
        )
        return "resumed"
    except WorkflowUpdateRPCTimeoutOrCancelledError:
        return "busy"
    except WorkflowUpdateFailedError as error:
        if isinstance(error.cause, ApplicationError) and error.cause.type == CONVERSATION_BUSY:
            return "busy"
    except RPCError as error:
        if error.status == RPCStatusCode.UNIMPLEMENTED:
            # A BYO Temporal too old for Updates. The signal works there.
            logger.warning("Temporal has no workflow Updates; chat replies fall back to signals")
        elif error.status != RPCStatusCode.NOT_FOUND:
            raise
        else:
            return "gone"
    try:
        await handle.signal(CrewWorkflow.human_input, message)
    except RPCError as error:
        if error.status != RPCStatusCode.NOT_FOUND:
            raise
        return "gone"
    return "resumed"


async def route_conversation_message(
    conn: AsyncConnection,
    deps: V1Deps,
    conversation_id: str,
    message: HumanMessage,
    audit_ctx: "WorkspaceContext",
    *,
    surface: str,
    client_message_id: str | None = None,
) -> RoutedMessage:
    """Conversation routing core — shared by the `/v1/conversations`
    endpoint and the widget runtime. The caller owns the transaction (and
    its RLS context); after commit it starts the turn routing decided on
    (`start_routed_turn`) and publishes the human message. `surface` labels
    the audit row (studio/v1/widget).

    Every message is recorded in `conversation_messages`, then it resumes a
    parked crew, starts a fresh turn, or queues behind the running one."""
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    # 1. Row lock — serializes racing messages (message-vs-message).
    row = (
        await conn.execute(
            text(
                "SELECT c.id, c.flow_id, c.current_workflow_id, c.end_user_id,"
                " c.preview_untrusted, f.task_queue, f.draft_definition, v.version"
                " FROM conversations c"
                " JOIN flows f ON f.id = c.flow_id"
                " LEFT JOIN flow_versions v ON v.id = f.active_version_id"
                " WHERE c.id = :id FOR UPDATE OF c"
            ),
            {"id": conversation_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"conversation {conversation_id} not found")
    # 2. A retry of a message already routed gets its first outcome back.
    if client_message_id is not None:
        seen = await find_routed(conn, conversation_id, client_message_id)
        if seen is not None:
            return seen
    # 3. Backpressure: the one cap on what a conversation can hold.
    queued = await count_queued(conn, conversation_id)
    if queued >= QUEUE_MAX:
        raise ApiError(
            429,
            "conversation_queue_full",
            f"conversation {conversation_id} already has {queued} messages waiting",
        )
    message_id = await insert_message(
        conn,
        workspace_id=deps.workspace_id,
        conversation_id=conversation_id,
        message=message,
        client_message_id=client_message_id,
    )
    touch = text(
        "UPDATE conversations SET last_active_at = now(), updated_at = now() WHERE id = :id"
    )
    # 4. A live pointer: the parked crew takes it, or a busy one queues it.
    workflow_id: str | None = row.current_workflow_id
    if workflow_id is not None:
        offered = await _offer_to_live_crew(deps, workflow_id, message, message_id)
        if offered == "resumed":
            await conn.execute(touch, {"id": conversation_id})
            return await settle(
                conn,
                message_id,
                disposition="resumed",
                run_id=workflow_id.removeprefix(f"conv-{conversation_id}-"),
            )
        if offered == "busy":
            run_id, _ = await _admit_chat_run(
                conn, deps, row, conversation_id, audit_ctx, surface=surface
            )
            await conn.execute(touch, {"id": conversation_id})
            return await settle(conn, message_id, disposition="queued", run_id=run_id)
    # 5. No live workflow. Messages still waiting means the turn holding them
    #    died before its advance: queue this one behind them, and start the
    #    oldest now.
    if queued > 0:
        run_id, _ = await _admit_chat_run(
            conn, deps, row, conversation_id, audit_ctx, surface=surface
        )
        routed = await settle(conn, message_id, disposition="queued", run_id=run_id)
        start = await advance_conversation(
            conn, conversation_id, expected_workflow_id=row.current_workflow_id
        )
        return replace(routed, start=start)
    # 6. Otherwise start a fresh turn bound to the same thread.
    run_id, version = await _admit_chat_run(
        conn, deps, row, conversation_id, audit_ctx, surface=surface
    )
    # The pointer first: a start that never reaches Temporal then leaves a
    # pending message behind a pointer to no open workflow, which the sweeper
    # finishes (design).
    await conn.execute(
        text(
            "UPDATE conversations SET current_workflow_id = :workflow_id,"
            " last_active_at = now(), updated_at = now() WHERE id = :id"
        ),
        {"workflow_id": crew_workflow_id(conversation_id, run_id), "id": conversation_id},
    )
    routed = await settle(conn, message_id, disposition="started", run_id=run_id)
    return replace(
        routed,
        start=TurnStart(
            run_id=run_id,
            flow_id=str(row.flow_id),
            flow_version=version,
            workspace_id=deps.workspace_id,
            conversation_id=conversation_id,
            end_user_id=row.end_user_id,
            preview_untrusted=row.preview_untrusted,
            task_queue=str(row.task_queue),
            message=message,
            message_id=message_id,
        ),
    )


@router.post(
    "/conversations/{conversation_id}/message",
    status_code=202,
    dependencies=[scope("run:flow")],
)
async def post_conversation_message(
    conversation_id: str, body: MessageIn, deps: DepsDep, context: V1AuthDep
) -> ConversationMessageAccepted:
    """Conversation routing: the row lock serializes racing messages.
    A crew waiting on a person takes the message; a crew still working
    queues it as the next turn, under its own run; with no live workflow it
    starts a fresh turn bound to the same thread. `429
    conversation_queue_full` once five messages are already waiting."""
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    message = HumanMessage(
        content=body.content, decision=body.decision, edited_args=body.edited_args
    )
    audit_ctx = _audit_ctx(deps, context)
    surface = "studio" if audit_ctx.principal.startswith("user:") else "v1"
    async with _tx(deps) as conn:
        routed = await route_conversation_message(
            conn,
            deps,
            conversation_id,
            message,
            audit_ctx,
            surface=surface,
            client_message_id=body.client_message_id,
        )
    await start_routed_turn(deps.temporal, routed)
    await _publish_human_message(deps, routed.run_id, message, message_id=routed.message_id)
    return ConversationMessageAccepted(
        run_id=routed.run_id, message_id=routed.message_id, disposition=routed.disposition
    )


async def retry_conversation_turn(
    conn: AsyncConnection,
    deps: V1Deps,
    conversation_id: str,
    run_id: str,
    audit_ctx: "WorkspaceContext",
    *,
    surface: str,
) -> tuple[str, CrewRunInput, str]:
    """Answer delivery: "Retry from where it failed". Admit a new run on
    the same conversation and thread that resumes the failed turn's last
    checkpoint, with no new message: work that turn finished is reused, and
    only what it left unfinished runs again.

    Refused (409) unless `run_id` is the conversation's latest turn, it
    failed, and its error is retryable or `platform.*`. A `workflow.*` or
    `resource.*` fault (the tenant's config) would fail the same way again, so
    the person fixes it first.
    Also refused while a turn is running or messages are waiting.

    The retry is pinned to the failed run's own version (a draft chat's
    snapshot is copied), because it resumes that run's checkpoint. Returns
    the new run id, its workflow input and the task queue; the caller starts
    the workflow after commit."""
    conversation = (
        await conn.execute(
            text(
                "SELECT c.id, c.current_workflow_id, c.end_user_id, c.preview_untrusted,"
                " f.task_queue FROM conversations c JOIN flows f ON f.id = c.flow_id"
                " WHERE c.id = :id FOR UPDATE OF c"
            ),
            {"id": conversation_id},
        )
    ).first()
    if conversation is None:
        raise ApiError(404, "not_found", f"conversation {conversation_id} not found")
    failed = (
        await conn.execute(
            text(
                "SELECT id, flow_id, flow_version, status, error FROM runs"
                " WHERE id = :id AND conversation_id = :c"
            ),
            {"id": run_id, "c": conversation_id},
        )
    ).first()
    if failed is None:
        raise ApiError(404, "not_found", f"run {run_id} is not a turn of {conversation_id}")
    latest = (
        await conn.execute(
            text(
                "SELECT id FROM runs WHERE conversation_id = :c"
                " ORDER BY created_at DESC, id DESC LIMIT 1"
            ),
            {"c": conversation_id},
        )
    ).scalar()
    if str(latest) != run_id:
        raise ApiError(409, "conflict", "only the conversation's latest turn can be retried")
    if failed.status != "failed":
        raise ApiError(409, "conflict", f"run {run_id} is {failed.status}, not failed")
    error = failed.error if isinstance(failed.error, dict) else {}
    code = str(error.get("code") or "")
    if not (error.get("retryable") or code.startswith("platform.")):
        raise ApiError(
            409,
            "conflict",
            f"this turn failed on {code or 'an error'} that a retry would hit again;"
            " fix the cause, then send a new message",
        )
    if conversation.current_workflow_id is not None or await count_queued(conn, conversation_id):
        raise ApiError(409, "conflict", f"conversation {conversation_id} has a turn in progress")
    message = (
        await conn.execute(
            text(
                "SELECT id, payload FROM conversation_messages"
                " WHERE conversation_id = :c AND run_id = :r ORDER BY seq LIMIT 1"
            ),
            {"c": conversation_id, "r": run_id},
        )
    ).first()

    await check_budget(conn, deps.workspace_id)  # A retry spends real tokens
    await check_concurrency(conn, deps.workspace_id)
    new_run_id = str(uuid7())
    version = int(failed.flow_version)
    if version == 0:
        if deps.object_store is None:
            raise ApiError(500, "internal", "object store is unavailable")
        snapshot = await deps.object_store.get_json(draft_definition_key(deps.workspace_id, run_id))
        if snapshot is None:
            raise ApiError(409, "conflict", f"run {run_id}'s draft snapshot is gone")
        await deps.object_store.put_json(
            draft_definition_key(deps.workspace_id, new_run_id), snapshot
        )
    await admit_run(
        conn,
        NewRun(
            id=new_run_id,
            workspace_id=deps.workspace_id,
            flow_id=str(failed.flow_id),
            flow_version=version,
            trigger_type="chat",
            conversation_id=conversation_id,
            replay_of_run_id=run_id,
            replay_scope="from",
            replay_step=error.get("node_id"),
        ),
        audit=RunAudit(
            ctx=audit_ctx,
            target_type="conversation",
            target_id=conversation_id,
            metadata={"surface": surface, "replay_of": run_id},
        ),
    )
    # The pointer first, as for a fresh turn: a start that never reaches
    # Temporal leaves a pointer the sweeper can see (design).
    workflow_id = crew_workflow_id(conversation_id, new_run_id)
    await conn.execute(
        text(
            "UPDATE conversations SET current_workflow_id = :workflow_id,"
            " last_active_at = now(), updated_at = now() WHERE id = :id"
        ),
        {"workflow_id": workflow_id, "id": conversation_id},
    )
    end_user_id = conversation.end_user_id
    turn = CrewRunInput(
        run_id=new_run_id,
        flow_id=str(failed.flow_id),
        flow_version=version,
        workspace_id=deps.workspace_id,
        conversation_id=conversation_id,
        untrusted_channel=end_user_id is not None or bool(conversation.preview_untrusted),
        end_user_id=str(end_user_id) if end_user_id is not None else None,
        resume_value=(
            HumanMessage.model_validate(message.payload).resume_payload()
            if message is not None
            else None
        ),
        retry_message_id=str(message.id) if message is not None else None,
    )
    return workflow_id, turn, str(conversation.task_queue)


class TurnRetryAccepted(BaseModel):
    """`run_id` is the new run that resumes the failed turn."""

    run_id: str
    replay_of_run_id: str


@router.post(
    "/conversations/{conversation_id}/turns/{run_id}/retry",
    status_code=202,
    dependencies=[scope("run:flow")],
)
async def post_conversation_turn_retry(
    conversation_id: str, run_id: str, deps: DepsDep, context: V1AuthDep
) -> TurnRetryAccepted:
    """Retry a conversation's failed latest turn from where it failed.
    A new run resumes the turn's last checkpoint on the same
    thread: what it finished is kept, and only the unfinished work runs
    again. `409 conflict` unless the turn is the latest, failed, and failed on
    a retryable or platform error, with no turn in progress."""
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    audit_ctx = _audit_ctx(deps, context)
    surface = "studio" if audit_ctx.principal.startswith("user:") else "v1"
    async with _tx(deps) as conn:
        workflow_id, turn, task_queue = await retry_conversation_turn(
            conn, deps, conversation_id, run_id, audit_ctx, surface=surface
        )
    await start_run(
        deps.temporal,
        CrewWorkflow.run,
        turn,
        run_id=turn.run_id,
        task_queue=task_queue,
        workflow_id=workflow_id,
    )
    return TurnRetryAccepted(run_id=turn.run_id, replay_of_run_id=run_id)


class RunDecisionIn(BaseModel):
    """One answer to a run parked for a person. `node_id` names the gate being
    answered — carried so a client that raced a resume is answering something
    it can still identify, and so the audit row says *what* was approved rather
    than only that something was.

    Both fields are optional because a run parks for two different reasons. An
    approval gate wants a verdict, and `node_id` identifies which gate. A
    crew node's `request_human_input` wants prose — the agent asked a
    question — and forcing an approve/reject onto it would hand the harness a
    decision dict where it is waiting for a reply string, which resumes the
    agent with nonsense. Omitting `decision` sends `message` through as a plain
    reply; the park's own event supplies the node id."""

    node_id: str = ""
    decision: Literal["approve", "reject"] | None = None
    message: str = ""


def _approval_evidence(payload: dict[str, Any]) -> dict[str, Any]:
    """The subject and attachment ids an approval gate put in front of its
    reviewer, from the `awaiting_human` event's payload. Empty for a
    gate that showed neither, so an ordinary approval's audit row is
    unchanged."""
    detail = _park_detail(payload)
    evidence: dict[str, Any] = {}
    subject = detail.get("subject")
    if isinstance(subject, str) and subject:
        evidence["subject"] = subject
    attachments = detail.get("attachments")
    if isinstance(attachments, list):
        ids = [
            entry["binary_id"]
            for entry in attachments
            if isinstance(entry, dict) and isinstance(entry.get("binary_id"), str)
        ]
        if ids:
            evidence["attachment_ids"] = ids
    return evidence


@router.post("/runs/{run_id}/human", status_code=202, dependencies=[scope("run:flow")])
async def post_run_decision(
    run_id: str, body: RunDecisionIn, deps: DepsDep, context: V1AuthDep
) -> MessageAccepted:
    """Answer a pipeline run parked on an approval gate.

    The crew path for this is `POST /v1/conversations/{id}/message` — a
    pipeline has no conversation to hang a reply off, so the decision is
    addressed to the run itself. Everything below it is the same mechanism:
    the same `human_input` signal, the same `HumanMessage` payload, so a
    future cross-run approval inbox has one thing to build on.

    409, never a silent no-op, when the run is not parked: an approval that
    arrives after someone else answered, or after the gate timed out, must
    tell the caller so rather than accepting a decision that changed nothing.
    Two reviewers racing is the expected case, not an edge case.

    The run row stays `awaiting_human` until the engine has
    processed the signal, so the status check alone let two racing reviewers
    both get a 202. Decisions on one run are now serialized by an advisory
    lock, and the first one's audit row claims the park (`park_seq`): a second
    decision on the same park is a 409 even before the engine catches up.
    """
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    audit_ctx = _audit_ctx(deps, context)
    message = HumanMessage(
        decision=body.decision,
        content=body.message,
        # Attribution comes from the authenticated caller, never from
        # the request body — "approved by" is the point of an approval gate.
        decided_by=audit_ctx.principal,
    )
    async with _tx(deps) as conn:
        # Held to commit: the claim check below and the audit row that makes
        # the claim are one critical section per run.
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"run-decision:{run_id}"}
        )
        row = (
            await conn.execute(text("SELECT id, status FROM runs WHERE id = :id"), {"id": run_id})
        ).first()
        if row is None:  # RLS already scoped the read to this workspace
            raise ApiError(404, "not_found", f"run {run_id} not found")
        if row.status != "awaiting_human":
            raise ApiError(
                409, "conflict", f"run {run_id} is not waiting for anyone (status {row.status})"
            )
        # `run-{run_id}` is the *top-level* execution, which is the
        # right address for a pipeline's own approval gate but not for a crew
        # running as a node — that crew is a child at `run-{run_id}-{prefix}`,
        # and it is the one holding the interrupt. Both parks name their
        # execution on the `awaiting_human` event, so the latest one says where
        # to signal; the plain run id stays the fallback for older runs.
        park = (
            await conn.execute(
                text(
                    "SELECT seq, payload FROM run_events WHERE run_id = :id"
                    " AND event = 'awaiting_human' ORDER BY seq DESC LIMIT 1"
                ),
                {"id": run_id},
            )
        ).first()
        payload = park.payload if park is not None else None
        target = f"run-{run_id}"
        parked_node = ""
        shown: dict[str, Any] = {}
        claim: dict[str, Any] = {}
        if park is not None:
            claim = {"park_seq": int(park.seq)}
            answered = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM audit_log WHERE action = 'run.approval'"
                        " AND target_type = 'run' AND target_id = :id"
                        " AND metadata->>'park_seq' = :seq LIMIT 1"
                    ),
                    {"id": run_id, "seq": str(park.seq)},
                )
            ).first()
            if answered is not None:
                raise ApiError(
                    409, "conflict", f"run {run_id} has already been answered at this gate"
                )
        if isinstance(payload, dict):
            shown = _approval_evidence(payload)
            detail = _park_detail(payload)
            # Read from the park's detail, where the engine puts them. Reading
            # the stored row's top level found nothing, so a crew nested in a
            # pipeline was always signalled at the parent's `run-{run_id}`.
            named = detail.get("workflow_id")
            if isinstance(named, str) and named:
                target = named
            at = detail.get("node_id")
            if isinstance(at, str):
                parked_node = at
        try:
            # Both workflow types declare `human_input` with the same
            # `HumanMessage` payload, and Temporal dispatches signals by name —
            # so one call answers a pipeline gate or a nested crew alike.
            await deps.temporal.get_workflow_handle(target).signal(
                PipelineWorkflow.human_input, message
            )
        except RPCError as error:
            if error.status != RPCStatusCode.NOT_FOUND:
                raise
            # The row still says parked but the execution is gone — the same
            # stale-pointer shape the conversation router handles, and the same
            # answer: tell the caller instead of pretending it landed.
            raise ApiError(
                409, "conflict", f"run {run_id} is no longer waiting for a decision"
            ) from error
        await record_audit(
            conn,
            audit_ctx,
            action="run.approval",
            target_type="run",
            target_id=run_id,
            # A crew reply names no gate, so fall back to the node the park
            # itself reported — an audit row that cannot say what was answered
            # is not much of an audit row.
            metadata={
                "node_id": body.node_id or parked_node,
                "decision": body.decision,
                # What the reviewer was shown, taken from the park the
                # engine published — never from the request — so "approved
                # this draft" is a claim the client cannot make up.
                **shown,
                # Which park this decision answered — the claim a second
                # racing decision is refused against.
                **claim,
            },
        )
    await _publish_human_message(deps, run_id, message)
    return MessageAccepted(run_id=run_id)


class ApprovalPage(BaseModel):
    items: list[ApprovalOut]
    next_cursor: str | None


@router.get("/approvals", dependencies=[scope("read:runs", partial="handler")])
async def list_approvals(
    request: Request,
    deps: DepsDep,
    authz: V1AuthzDep,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    flow_id: str | None = None,
    end_user_id: str | None = None,
    end_user_ref: str | None = None,
) -> ApprovalPage:
    """Every run waiting on a person, oldest first, cursor-paged.
    The same set as `GET /v1/runs?status=awaiting_human` with the
    same filters (`flow_id`, `metadata.<key>=<value>`, `end_user_id` or
    `end_user_ref`); each item adds what its gate asks.

    Answer with `POST /v1/runs/{run_id}/human`. **A 409 there is information,
    not a transient failure**: someone answered first, or the deadline
    passed. Refetch this list; never retry the decision."""
    limit, cursor = _page_query(limit, cursor)
    where, params = run_list_predicates("runs", flow_id=flow_id, statuses=["awaiting_human"])
    params["limit"] = limit
    _scope_runs(authz, where, params)
    if cursor:
        where.append("runs.id > :cursor")
        params["cursor"] = cursor
    async with _tx(deps) as conn:
        correlation = await _correlation_predicates(
            conn, request, end_user_id=end_user_id, end_user_ref=end_user_ref
        )
        if correlation is None:
            return ApprovalPage(items=[], next_cursor=None)
        where += correlation[0]
        params |= correlation[1]
        rows = (
            await conn.execute(
                text(
                    f"{APPROVAL_SELECT} WHERE {' AND '.join(where)} ORDER BY runs.id LIMIT :limit"
                ),
                params,
            )
        ).all()
    return ApprovalPage(
        items=[_approval_out(row) for row in rows],
        next_cursor=str(rows[-1].id) if len(rows) == limit else None,
    )


@router.post("/runs/{run_id}/cancel", status_code=202, dependencies=[scope("run:flow")])
async def cancel_run(run_id: str, deps: DepsDep, context: V1AuthDep) -> MessageAccepted:
    """A person asking a run to stop (the engine has always modelled
    `cancelled` — the budget kill-switch, an approval gate's own
    timeout — but nothing let a *person* ask for it; a runaway or simply
    wrong run had no way to be killed).

    Requests Temporal's own workflow cancellation; the workflow's
    catch-all (`PipelineWorkflow`/`CrewWorkflow`'s outer `except
    CancelledError`) finalizes the run row once cancellation is delivered —
    this call does not wait for that, the same async contract `/human`
    already has. A parked run cancels too and ends `cancelled`, not "still
    waiting". Shared by the studio Stop button and the `/v1` route; the
    body is `/human`'s
    `{run_id}` ack, so both async-accept routes answer alike.
    """
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    audit_ctx = _audit_ctx(deps, context)
    async with _tx(deps) as conn:
        row = (
            await conn.execute(
                text("SELECT id, status, conversation_id FROM runs WHERE id = :id"),
                {"id": run_id},
            )
        ).first()
        if row is None:  # RLS already scoped the read to this workspace
            raise ApiError(404, "not_found", f"run {run_id} not found")
        if row.status in TERMINAL_STATUSES:
            raise ApiError(
                409, "conflict", f"run {run_id} has already finished (status {row.status})"
            )
        # A conversation-routed run (chat: studio Test Chat, `/v1/conversations`,
        # the widget) executes as a `CrewWorkflow` under `conv-{conversation_id}-
        # {run_id}` (`route_conversation_message`'s deterministic id), not
        # `run-{run_id}` — that convention is for a directly-started run (a
        # pipeline test-run, a sync `/v1` trigger). Get the wrong one and this
        # always 409s a live chat run as "no longer running".
        workflow_id = (
            f"conv-{row.conversation_id}-{run_id}"
            if row.conversation_id is not None
            else f"run-{run_id}"
        )
        # Who asked, on the run itself (the run detail's "Stopped by"). In
        # this transaction, so a cancel that 409s below leaves no trace; the
        # first stop wins if two arrive.
        await conn.execute(
            text("UPDATE runs SET stopped_by = :who WHERE id = :id AND stopped_by IS NULL"),
            {"id": run_id, "who": audit_ctx.principal[:200]},
        )
        queued_message = None
        try:
            await deps.temporal.get_workflow_handle(workflow_id).cancel()
        except RPCError as error:
            if error.status != RPCStatusCode.NOT_FOUND:
                raise
            # Chat midturn message: a turn still waiting in its
            # conversation's queue has no workflow yet. Cancelling it takes it
            # and its message out of the queue (migration 1793300000).
            withdrawn = row.conversation_id is not None and row.status == "queued"
            if withdrawn:
                queued_message = (
                    await conn.execute(
                        text("SELECT id FROM conversation_messages WHERE run_id = :id"),
                        {"id": run_id},
                    )
                ).scalar_one_or_none()
                withdrawn = bool(
                    (
                        await conn.execute(
                            text("SELECT tamtree_cancel_queued_turn(CAST(:id AS uuid))"),
                            {"id": run_id},
                        )
                    ).scalar_one()
                )
            if not withdrawn:
                # Same stale-pointer shape `/human` handles: the row says live
                # but the execution is gone — tell the caller instead of a
                # silent no-op.
                raise ApiError(
                    409, "conflict", f"run {run_id}'s execution is no longer running"
                ) from error
        await record_audit(
            conn,
            audit_ctx,
            action="run.cancel",
            target_type="run",
            target_id=run_id,
            metadata={},
        )
    if queued_message is not None and deps.events is not None:
        # The queued bubble's `message_status`, on the run it sat under.
        await deps.events.publish(
            MessageStatusEvent(
                run_id=run_id,
                seq=0,
                ts=datetime.now(UTC),
                message_id=str(queued_message),
                status="cancelled",
            ),
            workspace_id=deps.workspace_id,
        )
    return MessageAccepted(run_id=run_id)


def extension_openapi(schema: dict[str, Any], prefix: str) -> dict[str, Any]:
    """An application extension's own API document: the paths under `prefix`
    (`/v1/x/{name}`) and only the component schemas they reach, so it neither
    describes the core's contract nor carries the core's models."""
    document = dict(schema)
    document["paths"] = {
        path: spec for path, spec in schema["paths"].items() if path.startswith(f"{prefix}/")
    }
    all_schemas: dict[str, Any] = schema.get("components", {}).get("schemas", {})
    reached: dict[str, Any] = {}
    pending = [document["paths"]]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                name = ref.rsplit("/", 1)[1]
                if name not in reached and name in all_schemas:
                    reached[name] = all_schemas[name]
                    pending.append(all_schemas[name])
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    document["components"] = {"schemas": dict(sorted(reached.items()))} if reached else {}
    return document


@router.get("/openapi.json", include_in_schema=False)
async def openapi_v1(request: Request) -> JSONResponse:
    """The committed-snapshot schema: the core's `/v1` paths only. An
    application extension's API routes (`/v1/x/{name}`) are its own contract,
    described by the extension, never here."""
    schema = dict(request.app.openapi())
    schema["paths"] = {
        path: spec
        for path, spec in schema["paths"].items()
        if path.startswith("/v1") and not path.startswith(f"{EXTENSION_API_PREFIX}/")
    }
    return JSONResponse(schema)

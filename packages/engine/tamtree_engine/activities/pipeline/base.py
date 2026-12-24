"""Shared by the pipeline activity modules: node-type sets, limits,
step helpers, and `_PipelineBase`.
"""

import asyncio
import contextvars
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast

import jsonschema
from tamtree_kernel import FlowDefinition, NodeInstance
from tamtree_kernel.events import (
    StepCompleteEvent,
    TokenEvent,
)
from tamtree_plugin_sdk import (
    AssetStore,
    Item,
    NodeConfigurationError,
    NodeManifest,
)
from tamtree_plugin_sdk.extensions import CredentialProvider
from tamtree_plugin_sdk.http_client import SafeHttpClient
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tamtree_engine.activities.boundary import (
    worker_misconfigured,
)
from tamtree_engine.assets import (
    DbAssetStore,
)
from tamtree_engine.digest import DigestHandle, DigestSignaller
from tamtree_engine.graph import (
    data_edges,
)
from tamtree_engine.models import (
    RunInput,
    RunOptions,
    StepRecord,
    capped_variables,
)
from tamtree_engine.runtime import RuntimeContext
from tamtree_engine.step_overrides import apply_step_overrides
from tamtree_engine.stores import (
    DeclarativeNodeGate,
    FlowProvider,
    ObjectStore,
    WorkspaceObjectStore,
    draft_definition_key,
    run_options_key,
    step_output_key,
)
from tamtree_engine.targets.toolbox import ToolboxGateway

if TYPE_CHECKING:
    from tamtree_kernel.events import RunEvent


# Reserved core node types the workflow treats specially: Wait is a
# durable timer, crews run as child workflows (crew-as-node), and
# sub-workflows run as child pipelines. The utility-node package
# registers all of them under these names.
WAIT_NODE_TYPES = frozenset({"tamtree.wait"})
CREW_NODE_TYPES = frozenset({"tamtree.crew"})
SUBFLOW_NODE_TYPES = frozenset({"tamtree.subworkflow"})

# Loop: the same child-pipeline machinery, run once per pass. Reserved for
# the same reason — the workflow, not an activity, decides how many times.
LOOP_NODE_TYPES = frozenset({"tamtree.loop"})
# In a pipeline: the run parks on a person's decision. Reserved for the
# same reason Wait is — the workflow, not an activity, holds the park, because
# only workflow code can wait durably for a signal at zero compute.
APPROVAL_NODE_TYPES = frozenset({"tamtree.approval"})


# How long a gate waits by default when the author leaves the field empty. The
# manifest carries the same number; this is the parse-side floor for a stored
# definition that predates the param or has it blank.
DEFAULT_APPROVAL_TIMEOUT_S = 86400.0


# The trigger a callable sub-workflow must carry: it receives the
# parent's staged items and declares the `input_schema` contract.
SUBWORKFLOW_TRIGGER_TYPES = frozenset({"tamtree.subworkflow_trigger"})


# The envelope a `tamtree.return` step stamps on its items, which is how a body
# declares what it produced instead of having it guessed at. Spelled out here
# rather than imported: the engine does not depend on `tamtree_nodes` (rule 7,
# vendor neutrality), which is the same reason the node *types* above are
# literals. `utility.RETURN_KEY` is the other half and must not drift —
# `test_return_key_matches_the_engine` pins them together.
RETURN_KEY = "_return"


# How many upstream output docs a `$node` step fetches from the object store
# at once: enough to hide per-request latency, few enough not to open a
# connection per node of a large flow.
_NODE_ITEMS_FAN_OUT = 8


# The node attempt this step activity is running, when it is
# not Temporal's own counter — a step the workflow re-dispatched after a
# resumed half failed (`attempt_base`), or the `finish_node`/`poll_node` half of
# a suspended step, which belongs to the attempt that suspended. Set per step
# activity; each activity runs in its own task, so it never leaks between them.
_STEP_ATTEMPT: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "tamtree_step_attempt", default=None
)


# Set while `test_step` runs a step ephemerally. The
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
    step: the editor starts a real `scope=step` run instead."""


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
    """Input-schema contract: every item a parent hands a sub-workflow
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


# A webhook Wait's wait when the author set none, and the ceiling the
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


def _port_counts(outputs: Mapping[str, Sequence[Any]]) -> dict[str, int]:
    """The per-port item breakdown a completion carries. A port that emitted
    nothing keeps its `0` rather than being dropped — "the false branch took no
    items" and "there is no false branch" are different answers, and the run
    tree has to be able to tell them apart."""
    return {port: len(items) for port, items in outputs.items()}


def _state_snapshot(
    dispatched: Mapping[str, Any], updates: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """The run's `$vars` as of the **end of this step**, capped for storage.

    `dispatched` is what the step was handed (`inp.variables`, fixed when the
    activity was dispatched) and `updates` is what it wrote. Their union is the
    state the *next* step will see, which is the same thing as the state at the
    end of this one — so one expression serves both the succeeded and the failed
    write, with the failed one simply passing no updates. That is not a
    shortcut: the engine makes "a failed node writes nothing" true by construction, so
    a failure's snapshot *is* what it was dispatched with, and recording it is
    what lets a reader answer "what was `$vars` when it broke" (architect).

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
        seq=0,  # stamped by the publisher
        ts=datetime.now(UTC),
        step_id=step_id,
        status=status,
        duration_ms=duration_ms,
        output_ref=output_ref,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        # The identity `step_start` already carried. `node_id` repeats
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


class _DeclarativeNode:
    """A workspace declarative node, wearing the `Node` protocol's clothes.

    The whole design of the declarative tier is that nothing downstream of the
    resolution point knows which tier answered, and this is where that is paid
    for on the canvas: it exposes `manifest` + `execute(ctx)`, so `_execute_step`
    plans it, guards it, records it and prices it through exactly the code path a
    registry node takes. There is no declarative branch in the step machinery,
    and that is the property worth keeping.

    Everything it needs comes off the context the step already built — params
    (expression-resolved), the bound credential, the input items, and the
    egress-policed client. The gate does the one thing this side of the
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
            # return type for the surface, and this narrows it back.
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


class _PipelineBase:
    """The shared deps every pipeline activity class is built on: the
    runtime context, and the reads and writes they all use."""

    def __init__(
        self, ctx: RuntimeContext, *, digest_signaller: DigestSignaller | None = None
    ) -> None:
        self._ctx = ctx
        # Digest: what `ctx.digests` signals a key's workflow through. None on a
        # worker that cannot reach Temporal (the CLI local runner): the item is
        # still stored, and the sweep is what would signal it.
        self._digest_signaller = digest_signaller

    def _store(self) -> ObjectStore:
        if self._ctx.object_store is None:
            raise worker_misconfigured("an object store")
        return self._ctx.object_store

    def _flows(self) -> FlowProvider:
        if self._ctx.flows is None:
            raise worker_misconfigured("a flow provider")
        return self._ctx.flows

    async def _manifests(self, workspace_id: str) -> dict[str, NodeManifest]:
        """The node catalog this workspace sees: the registry, plus its own
        declarative nodes.

        Workspace-scoped because half of it is tenant data — which is also why
        this is `async` and takes an id, where it used to be a plain registry
        read. **Code wins a name clash**: `setdefault` leaves an installed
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
        same precedence as every other resolution point. The declarative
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
        """Nesting: a nested run shares the parent's `run_id`, so its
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

    def _toolbox_gateway(self, run: RunInput, node_id: str) -> ToolboxGateway:
        """`ctx.run_toolbox` for this step. The step key is unique per
        attempt and safe as a Docker or Kubernetes name, because the agent
        names the step's network and pods after it."""
        try:
            attempt = activity.info().attempt
        except RuntimeError:  # outside an activity (tests, the local runner)
            attempt = 1
        digest = hashlib.sha256(f"{run.run_id}/{node_id}/{attempt}".encode()).hexdigest()
        return ToolboxGateway(
            images=self._ctx.registry.toolbox_images(),
            agent=self._ctx.toolbox,
            db=self._ctx.asset_db,
            workspace_id=run.workspace_id,
            run_id=run.run_id,
            step_key=f"tt-{digest[:16]}",
        )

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
        it. Only runs that carry an options doc can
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
            # Editor test-run: the draft definition was snapshotted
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
        """Kill-switch check at the step boundary — piggybacks on the
        step activity so the workflow never needs an extra activity call."""
        if self._ctx.runs is None:
            return False
        return await self._ctx.runs.budget_exceeded(workspace_id)

    async def _publish(self, event: "RunEvent", *, workspace_id: str) -> None:
        """Delivery split: token deltas ride the best-effort channel,
        every other event the replayable lifecycle stream (seq stamped by
        the publisher). `workspace_id` is the run's: the persisting sink
        writes an RLS-scoped row and cannot derive it from the event,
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

    async def _run_options(self, run: RunInput) -> RunOptions:
        """The run's options doc (partial execution,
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
        never execute (durable timer), so edges from a Wait node resolve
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
        """`$node("Name")` / `$node("Name", "port")` sources: every other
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

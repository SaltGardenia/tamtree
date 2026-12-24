"""Running one node step, and the error port of a failed one."""

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from tamtree_kernel import FlowDefinition, NodeInstance
from tamtree_kernel.errors import RunError, TamtreeRunError, classify
from tamtree_kernel.events import (
    StepStartEvent,
)
from tamtree_plugin_sdk import (
    Item,
    NodeConfigurationError,
    NodeManifest,
    StepExecutionError,
)
from tamtree_plugin_sdk.suspension import (
    PollOutcome,
    ResumeEvent,
    StepSuspended,
    can_poll,
    can_resume,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory

from tamtree_engine.activities.boundary import (
    findings_detail,
    run_error_boundary,
)
from tamtree_engine.activities.guardrails import StepGuard, build_step_guard
from tamtree_engine.activities.pipeline.base import (
    _EPHEMERAL_RECORDS,
    _NEEDS_REAL_RUN,
    _STEP_ATTEMPT,
    StepNeedsRealRun,
    _port_counts,
    _state_snapshot,
    _step_complete_event,
)
from tamtree_engine.activities.pipeline.node_context import _NodeExecutionContext
from tamtree_engine.activities.pipeline.pricing import _Pricing
from tamtree_engine.activities.pipeline.waits import WaitActivities
from tamtree_engine.expressions import ExpressionError
from tamtree_engine.graph import (
    SideEffectMode,
    blocked_step_message,
    coerce_variable_updates,
    side_effect_mode,
)
from tamtree_engine.models import (
    NodeStepInput,
    PersistErrorOutputInput,
    ResumeStepInput,
    StepRecord,
    StepResult,
    StepTestInput,
    StepTestResult,
    SuspensionInfo,
    capped_findings,
    capped_logs,
    capped_output_preview,
)
from tamtree_engine.stores import (
    WorkspaceObjectStore,
    nested_trigger_input_key,
)

# A node step is scheduled with `heartbeat_timeout=30s` (`workflows/pipeline.py`), which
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


async def _call_resume(
    impl: Any, ctx: "_NodeExecutionContext", event: ResumeEvent
) -> dict[str, list[Item]]:
    """The node's optional `resume`. It finishes the step; suspending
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
    """One call to the node's optional `poll`."""
    if not can_poll(impl):
        raise NodeConfigurationError("This node has no poll method.")
    try:
        outcome = await impl.poll(ctx)
    except StepSuspended:
        raise NodeConfigurationError("This node suspended from inside poll.") from None
    if not isinstance(outcome, PollOutcome):
        raise NodeConfigurationError("This node's poll did not return a PollOutcome.")
    return outcome


def _mentions_node(params: Mapping[str, Any]) -> bool:
    """Whether a step can read `$node(...)`. Only `ctx.param` evaluates
    expressions against `node_items`, and only over the node's own params;
    the evaluator accepts `$node` only spelled exactly so, so a step whose
    params never contain the text cannot reach another node's output."""
    return "$node" in json.dumps(params, default=str)


def _mentions_resume_url(params: Mapping[str, Any]) -> bool:
    text = json.dumps(params, default=str)
    return "$execution" in text and "resume_url" in text


def _step_error_bag(error: Exception) -> dict[str, str]:
    """What a failed step records about why, for the run page to render.

    A expression failure gets its structure back rather than being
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
        # The node wrote this sentence for the author (contract: it is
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
        # step, and still sanitizes a `platform`/`transient` sentence.
        return (classify(error, node_id=node_id),)
    return ()


def _items_in(inputs: Mapping[str, Sequence[Any]]) -> int:
    """How many items a step received, summed across every input port. A
    Merge reads two ports, so the count has to mean "what arrived", not "what
    arrived on main"."""
    return sum(len(items) for items in inputs.values())


def _bag_line(bag: Mapping[str, str]) -> int | None:
    """The step bag's `line`, back as the int the wire carries — `None` when
    absent or not a number (the bag is stringified, `_step_error_bag`)."""
    raw = bag.get("line")
    return int(raw) if raw is not None and raw.isdigit() else None


@dataclass(frozen=True)
class _PreparedStep:
    """What `_prepare_step` hands the node: its context, the side-effect
    guard's verdict, and the event a callback phase resumes on."""

    exec_ctx: _NodeExecutionContext
    effect: SideEffectMode | None
    event: ResumeEvent | None


@dataclass(frozen=True)
class _StepFrame:
    """The step's fixed facts, from before it runs to its terminal write."""

    step_index: int
    started: float
    step_path: str
    items_in: int
    dry_run: bool


@dataclass(frozen=True)
class _NodeRun:
    """What the node's phase came back with."""

    outputs: dict[str, list[Item]]
    suspension: SuspensionInfo | None
    pending: PollOutcome | None


class StepActivities(WaitActivities, _Pricing):
    """Running one node step, and the error port of a failed one."""

    @activity.defn
    @run_error_boundary
    async def run_node(self, inp: NodeStepInput) -> StepResult:
        """Execute one standard/declarative/code node."""
        return await self._execute_step(inp)

    @activity.defn
    @run_error_boundary
    async def run_agent_step(self, inp: NodeStepInput) -> StepResult:
        """One LLM node call: the same execute/persist path as
        `run_node` — the AI node resolves its profile via `ctx.model_profile`
        and streams `TokenEvent`s live through `ctx.emit_event` — kept as its
        own activity so the timeout/retry envelope and workflow
        histories stay stable. The guardrails wrap this seam with the inline
        guardrail tier (check-in on the loaded inputs, check-out with
        regenerate-once-then-block on the outputs); no gateway or no
        detectors installed ⇒ the earlier path, unchanged."""
        guard = await build_step_guard(
            self._ctx, publish=self._run_publisher(inp.run), run=inp.run, step_id=inp.node_id
        )
        return await self._execute_step(inp, guard=guard)

    @activity.defn
    @run_error_boundary
    async def test_step(self, inp: StepTestInput) -> StepTestResult:
        """Run one step for the editor's Test step,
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
        """The second half of a step that suspended for a callback. The
        workflow was signalled; this runs the node's `resume` over the stored
        body on the node's own queue. Safe to retry: `resume` reads what was
        stored and never calls out again."""
        return await self._execute_step(inp)

    @activity.defn
    @run_error_boundary
    async def poll_node(self, inp: ResumeStepInput) -> StepResult:
        """One poll tick of a suspended step — `succeeded` when the
        node's `poll` reports done, `suspended` again while it is pending."""
        return await self._execute_step(inp)

    async def _ensure_plugin_enabled(self, workspace_id: str, node_type: str) -> None:
        """Refuse a step whose owning plugin was disabled for the workspace
        after the run started. One indexed read per step, only when a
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
        """One step activity, in one of three phases:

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
        inputs = await self._step_inputs(
            inp, definition, manifests, node, inputs_override, item_index
        )
        prepared = await self._prepare_step(
            inp, definition, manifests, node, manifest, inputs, phase
        )
        exec_ctx = prepared.exec_ctx
        frame = _StepFrame(
            step_index=definition.nodes_in_order.index(inp.node_id),
            started=time.monotonic(),
            step_path=self._step_id(inp.run, inp.node_id),
            # The input count is knowable now, before the step runs, and it is
            # the half of `items in → out` a *running* row can honestly show. The
            # output half arrives with the terminal write; `record_step` coalesces,
            # so neither erases the other.
            items_in=_items_in(inputs),
            dry_run=prepared.effect == "dry_run",
        )
        # A resumed half is the same step, already opened: its row is
        # `running` and its start event went out when it was dispatched.
        if phase == "execute":
            await self._open_step(inp, node, frame)
        try:
            ran = await self._run_node(
                inp, guard, definition, node, manifest, impl, inputs, prepared, phase, attempt
            )
        except Exception as error:
            failure = await self._fail_step(inp, node, exec_ctx, frame, inputs, error, phase)
            if failure is None:
                raise
            raise failure from error
        finally:
            await exec_ctx.aclose()
        if ran.suspension is not None:
            return StepResult(step_id=inp.node_id, status="suspended", suspension=ran.suspension)
        if ran.pending is not None:
            assert isinstance(inp, ResumeStepInput) and inp.deadline is not None
            return StepResult(
                step_id=inp.node_id,
                status="suspended",
                suspension=SuspensionInfo(
                    kind="poll",
                    deadline=inp.deadline,
                    attempt=attempt,
                    retry_after_s=ran.pending.retry_after_s,
                ),
            )
        return await self._complete_step(inp, node, exec_ctx, frame, ran.outputs)

    async def _step_inputs(
        self,
        inp: NodeStepInput | ResumeStepInput,
        definition: FlowDefinition,
        manifests: dict[str, NodeManifest],
        node: NodeInstance,
        inputs_override: dict[str, list[Item]] | None,
        item_index: int | None,
    ) -> dict[str, list[Item]]:
        """The step's input items, by port: loaded from upstream (or given),
        narrowed to one item for a test step, plus a trigger's payload."""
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
            # Triggered runs: the ingress persisted the inbound payload
            # at run creation; inject it as the trigger node's input. A nested
            # pipeline-as-tool call stages its input under the
            # prefixed key instead of clobbering the parent's trigger doc.
            doc = await self._store().get_json(
                nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, inp.run.step_prefix)
            )
            if isinstance(doc, dict):
                for port, raw_items in doc.items():
                    inputs.setdefault(port, []).extend(
                        Item.model_validate(raw) for raw in raw_items
                    )
        return inputs

    async def _prepare_step(
        self,
        inp: NodeStepInput | ResumeStepInput,
        definition: FlowDefinition,
        manifests: dict[str, NodeManifest],
        node: NodeInstance,
        manifest: NodeManifest | None,
        inputs: dict[str, list[Item]],
        phase: Literal["execute", "callback", "poll"],
    ) -> "_PreparedStep":
        """What the node runs with: its `$node` sources, resume URLs and
        state, the side-effect guard's verdict, and its execution context."""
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
        # forged cross-tenant `storage_key` before dereference (the tenant
        # wrapper).
        ws_store = WorkspaceObjectStore(self._store(), inp.run.workspace_id)
        # `$execution.resume_url`: minted now, because minting is I/O and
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
        # The side-effect guard. A test (an eval case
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
            # `ctx.run_tool`: the Agent step's tool loop runs on the same
            # runtime the crew harness does.
            tool_runtime=self._ctx.tool_runtime,
            # `ctx.run_toolbox` (capability packs B1): admission against this
            # workspace's verified Targets, then the Toolbox agent.
            toolbox=self._toolbox_gateway(inp.run, node.id),
            publish=self._run_publisher(inp.run),
            credential_provider=self._credential_provider(),
            # The workspace Asset Library seam (`ctx.assets`).
            # `Save Asset` graduates run bytes into a durable library object;
            # `Load/List Asset` read them back. Bound to this run/workspace so
            # the node can never reach another tenant's library; None when the
            # worker has no DB handle (in-memory/dev boots).
            assets=self._asset_store(ws_store, inp.run),
            # The one retrieval seam, behind both `ctx.knowledge()`
            # and `ctx.knowledge_search()`. Passed straight through — it is
            # already workspace-scoped per call, so unlike the asset store it
            # needs no per-run binding. None on a worker booted without one, and
            # the node then fails loudly.
            retriever=self._ctx.retriever,
            # The write half, behind `ctx.indexing()`. Passed straight
            # through for the same reason the retriever is — it scopes every
            # call by workspace itself, so there is nothing to bind per run.
            indexer=self._ctx.indexer,
            egress_block_private=self._ctx.settings.egress_block_private,
            # `$vars`: the snapshot the workflow sent with this dispatch.
            variables=inp.variables,
            # The detectors a `Check` node names, reaching the same
            # backends a crew reaches. Empty on a worker booted without them.
            detectors=self._ctx.registry.guardrails(),
            guardrails=self._ctx.guardrails,
            # The clouds the Cloud Function node can call. Handed over
            # the way detectors are, so the node never touches the registry.
            function_providers=self._ctx.registry.function_providers(),
            # sheet-records: the lists the Records nodes read, handed over the
            # same way, so the nodes never touch the registry either.
            record_sources=self._ctx.registry.record_sources(),
            public_url=self._ctx.settings.public_url,
            # Where `ctx.prepare_resume` mints a token, and the ceiling
            # it caps a wait at.
            resume_tokens=self._ctx.resume_tokens,
            max_suspend_s=self._ctx.settings.max_suspend_s,
            # Digest: `ctx.digests` for the Add to Digest step, bound to this
            # step so a retried attempt re-adds nothing (`source_ref`).
            digests=self._digest_handle(inp.run, node.id),
            # What `ctx.state()` answers in `resume`/`poll`.
            state=resume_state,
            resume_urls=resume_urls,
            dry_run=effect == "dry_run",
        )
        return _PreparedStep(exec_ctx=exec_ctx, effect=effect, event=event)

    async def _open_step(
        self, inp: NodeStepInput | ResumeStepInput, node: NodeInstance, frame: "_StepFrame"
    ) -> None:
        """The step's `running` row and its start event."""
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=frame.step_path,
                node_type=node.type,
                step_index=frame.step_index,
                status="running",
                items_in=frame.items_in,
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
                step_path=frame.step_path,
            ),
            workspace_id=inp.run.workspace_id,
        )

    async def _run_node(
        self,
        inp: NodeStepInput | ResumeStepInput,
        guard: "StepGuard | None",
        definition: FlowDefinition,
        node: NodeInstance,
        manifest: NodeManifest | None,
        impl: Any,
        inputs: dict[str, list[Item]],
        prepared: "_PreparedStep",
        phase: Literal["execute", "callback", "poll"],
        attempt: int,
    ) -> "_NodeRun":
        """Runs the node's phase, inside the failure envelope: its outputs,
        or how it suspended, or the poll still pending."""
        exec_ctx = prepared.exec_ctx
        outputs: dict[str, list[Item]]
        suspension: SuspensionInfo | None = None
        pending: PollOutcome | None = None
        # Heartbeat in the background for as long as the node runs: the
        # 30 s heartbeat timeout is worker-crash detection, not a duration
        # ceiling (see `_heartbeating`). Covers the guardrail passes too —
        # a detector calling out to a gateway is just as slow as a node.
        async with _heartbeating(_STEP_HEARTBEAT_S):
            if prepared.effect == "blocked":
                assert manifest is not None
                raise NodeConfigurationError(blocked_step_message(node, manifest))
            if phase == "execute":
                if guard is not None:
                    # In-pass inside the failure envelope: a guardrail
                    # block records/publishes its decision, then fails the
                    # step through the same path as any node error (ledger +
                    # failed StepRecord).
                    exec_ctx.replace_inputs(await guard.check_inputs(inputs))
                try:
                    outputs = await impl.execute(exec_ctx)
                except StepSuspended as signal:
                    if _EPHEMERAL_RECORDS.get() is not None:
                        raise StepNeedsRealRun(_NEEDS_REAL_RUN) from None
                    # Not an error — the node handed its work off.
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
                assert prepared.event is not None  # loaded with the phase
                outputs = await _call_resume(impl, exec_ctx, prepared.event)
            else:
                outcome = await _call_poll(impl, exec_ctx)
                if outcome.done:
                    outputs = outcome.output or {}
                else:
                    pending, outputs = outcome, {}
        # `$vars`: check what the step wrote against the flow's
        # declarations, inside the failure envelope — a variable written
        # with the wrong type fails the step like any other node error,
        # rather than poisoning the run's state for everything downstream.
        if exec_ctx.variable_updates:
            exec_ctx.variable_updates = coerce_variable_updates(
                definition.variables, exec_ctx.variable_updates
            )
        return _NodeRun(outputs=outputs, suspension=suspension, pending=pending)

    async def _fail_step(
        self,
        inp: NodeStepInput | ResumeStepInput,
        node: NodeInstance,
        exec_ctx: _NodeExecutionContext,
        frame: "_StepFrame",
        inputs: dict[str, list[Item]],
        error: Exception,
        phase: Literal["execute", "callback", "poll"],
    ) -> ApplicationError | None:
        """Records a failed step and publishes its end, then says how to
        raise it: the error to raise from `error`, or `None` to re-raise it."""
        # (step 4): a step that failed after preparing a resume
        # token revokes it, so a late callback finds nothing to resume.
        await self._revoke_tokens(inp.run.workspace_id, exec_ctx.prepared_tokens)
        duration_ms = int((time.monotonic() - frame.started) * 1000)
        # Tokens burned by the failing attempt are real spend: price and
        # ledger them on the failed step too.
        usage = await self._price_usage(exec_ctx.usage)
        bag = _step_error_bag(error)
        findings = capped_findings(exec_ctx.findings)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=frame.step_path,
                node_type=node.type,
                step_index=frame.step_index,
                status="failed",
                duration_ms=duration_ms,
                # A step that raised emitted nothing, and that is a
                # measured zero rather than an unknown — `50 → 0` on the
                # failing row is exactly the reading that locates the break.
                items_in=frame.items_in,
                items_out=0,
                ports={},
                # Architect: capture state on a failure too. "What was
                # `$vars` when it broke" is the question a failure is asked,
                # and a success-only write cannot answer it. No updates:
                # A failed node writes nothing, so this is exactly
                # what the step was dispatched with.
                variables=_state_snapshot(inp.variables),
                # (F): what it printed before it broke — the half of a
                # failed step the author actually reads. Reported by the
                # node before it raised, so this is the same buffer the
                # success path drains.
                logs=capped_logs(exec_ctx.logs),
                sent=exec_ctx.sent_record(),
                findings=findings,
                error={
                    **bag,
                    # How many items went down with this step. A step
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
                step_path=frame.step_path,
                items_in=frame.items_in,
                items_out=0,
                ports={},
                variables=_state_snapshot(inp.variables),
                # The editor's copy of a Code step's failure line — it reads
                # SSE, not the step row the run page reads.
                error_line=_bag_line(bag),
                code_hash=bag.get("code_hash"),
                dry_run=frame.dry_run,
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
            return None
        return ApplicationError(
            str(error),
            # A failure the author caused — a expression that does
            # not work out, or a node that says it is misconfigured — is
            # their configuration, and the run banner has to say so rather
            # than apologise for an outage. `field` rides along so the
            # editor can open the offending parameter.
            *_authoring_run_error(error, inp.node_id),
            # What the step found, for the `on_error` item the
            # workflow builds when this step routes its failure on.
            *findings_detail(findings),
            type=type(error).__name__,
            category=ApplicationErrorCategory.BENIGN,
            # …with one exception: a node that says it is *misconfigured*
            # can never succeed on attempt two, so retrying only delays the
            # failure and buries its message under
            # RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED — the original
            # crew-lead-in-a-pipeline bug this plan opened with. `packages/ai`
            # may not import temporalio, so `NodeConfigurationError`
            # is how a node carries that intent across the layer boundary.
            # An expression error is deterministic for the same reason: the
            # inputs a retry re-evaluates are the ones already loaded.
            # `StepExecutionError` is deliberately **not** in this list even
            # though it is classified above: it says whose failure this is,
            # not whether repeating it could help, and a step that ran and
            # went wrong keeps the retry budget it has always had — unless
            # the node says otherwise (below).
            #
            # The same holds for a node's `resume`, which reads a
            # stored callback — it will fail the same way every time. The
            # workflow's re-dispatch is how that step is retried.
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
        )

    async def _complete_step(
        self,
        inp: NodeStepInput | ResumeStepInput,
        node: NodeInstance,
        exec_ctx: _NodeExecutionContext,
        frame: "_StepFrame",
        outputs: dict[str, list[Item]],
    ) -> StepResult:
        """Stores a finished step's output, records it and publishes its end."""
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
        duration_ms = int((time.monotonic() - frame.started) * 1000)
        usage = await self._price_usage(exec_ctx.usage)
        # The same dict `emitted_ports` is derived from, counted instead of
        # filtered — so the per-port breakdown and the branch-pruning decision
        # can never disagree about what this step emitted.
        ports = _port_counts(outputs)
        items_out = sum(ports.values())
        # What the run remembers now this step is done — dispatched state
        # plus this step's own writes, which are already type-checked against
        # the declarations above.
        state = _state_snapshot(inp.variables, exec_ctx.variable_updates)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=frame.step_path,
                node_type=node.type,
                step_index=frame.step_index,
                status="succeeded",
                output_ref=ref,
                duration_ms=duration_ms,
                tokens_in=usage.tokens_in,
                tokens_out=usage.tokens_out,
                cost_usd=usage.cost_usd,
                cost_source=usage.cost_source,
                provider=usage.provider,
                model=usage.model,
                items_in=frame.items_in,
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
                step_path=frame.step_path,
                items_in=frame.items_in,
                items_out=items_out,
                ports=ports,
                variables=state,
                dry_run=frame.dry_run,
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
            # `$vars`: only a succeeded step reports its writes. Every
            # failure path returns or raises before here, which is what makes
            # "a failed node writes nothing" true by construction.
            variable_updates=exec_ctx.variable_updates,
        )

    @activity.defn
    @run_error_boundary
    async def persist_error_output(self, inp: PersistErrorOutputInput) -> StepResult:
        """Materialize the error item for continue/error_output routing:
        `continue` emits it on "main", `error_output` on the "error" port."""
        ref = self._output_key(inp.run, inp.node_id)
        payload: dict[str, Any] = {"error": {"code": inp.code, "message": inp.message}}
        # A step that reported findings hands them on, so the branch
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
                # The error item is one item on one port. Whether the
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

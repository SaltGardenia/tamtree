"""Loading a run's execution plan."""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Literal

from tamtree_kernel import FlowDefinition, NodeInstance
from tamtree_kernel.contract import output_schema
from tamtree_kernel.errors import TamtreeRunError
from tamtree_plugin_sdk import (
    NodeManifest,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tamtree_engine.activities.boundary import (
    run_error_boundary,
)
from tamtree_engine.activities.pipeline.base import (
    APPROVAL_NODE_TYPES,
    CREW_NODE_TYPES,
    DEFAULT_APPROVAL_TIMEOUT_S,
    LOOP_NODE_TYPES,
    SUBFLOW_NODE_TYPES,
    WAIT_NODE_TYPES,
    _approval_on_timeout,
    _approval_timeout_s,
    _PipelineBase,
    _port_counts,
    _step_complete_event,
    _wait_webhook,
)
from tamtree_engine.graph import (
    DEFAULT_CREW_LEAD_TYPES,
    ExecutionPlan,
    data_edges,
    pin_output_doc,
    scoped_plan,
)
from tamtree_engine.models import (
    NodeRole,
    PlanEdge,
    PlanNode,
    PublishedFlow,
    RunInput,
    StepRecord,
    StepResult,
    WorkflowPlan,
    capped_output_preview,
)
from tamtree_engine.runtime import TQ_DEFAULT
from tamtree_engine.stores import (
    step_output_key,
)

# A pass costs roughly a dozen history events (stage, child, collect, and
# in `while` mode a condition), so 500 passes stays comfortably inside
# Temporal's limits and `PipelineWorkflow` still never needs Continue-As-New.
MAX_LOOP_ITERATIONS = 500


MAX_LOOP_BATCH_SIZE = 1000


#: A precompleted step's planner source, as its row records it.
_STAND_IN: dict[str, Literal["recorded", "case", "pinned"]] = {
    "recorded": "recorded",
    "mocked": "case",
    "pinned": "pinned",
}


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


def _optional_usd(raw: Any) -> float | None:
    """A cost-cap param as dollars, or None when unset. A value that is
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
    """A loop's numeric knob, read once at plan time and clamped into range.
    Clamping rather than rejecting is deliberate: the bounds exist to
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


def _loop_batch_size(node: NodeInstance) -> int:
    return _loop_int(node, "batch_size", 1, 1, MAX_LOOP_BATCH_SIZE)


def _loop_max_iterations(node: NodeInstance) -> int:
    return _loop_int(node, "max_iterations", 25, 1, MAX_LOOP_ITERATIONS)


class PlanActivities(_PipelineBase):
    """Loading a run's execution plan."""

    async def _recorded_outputs(
        self, run: RunInput, source_run_id: str, node_ids: Iterable[str]
    ) -> dict[str, dict[str, list[dict[str, object]]]]:
        """Every step's recorded output doc in a past run,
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
        pre-completed StepResult: downstream input loading and `$node()`
        reads find the doc exactly as if the node had run.

        `doc` is the output by port, from a test case's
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
        # A pinned node emits its pinned items without ever receiving any —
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
                # Which stand-in, from which run, and whether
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
        """Load + validate the flow snapshot, compute the plan.

        Pinned nodes never execute — their draft-stored outputs are
        persisted here and returned as pre-completed StepResults. A run with
        a start node (partial execution) narrows the plan to that node and
        its downstream; every boundary source must be pinned. The explicit
        start node always executes, pin or not — that is what was asked for.

        The run goes `queued -> running` *first*, before anything here can
        fail. The state machine has no `queued -> failed` edge, so a plan that refused (an
        unpublished child flow, a broken definition) used to leave the row
        `queued`: `finalize_run` hit an illegal transition, the workflow failed
        on top of the real error, and the run sat queued forever.
        """
        if self._ctx.runs is not None:  # queued -> running; a retry is a no-op
            await self._ctx.runs.transition_run(run.workspace_id, run.run_id, "running")
        definition = await self._definition(run)
        manifests = await self._manifests(run.workspace_id)
        plan = ExecutionPlan(definition, manifests)  # validates
        options = await self._run_options(run)
        start_node_id = options.start_node_id
        scope = options.resolved_scope
        if start_node_id is not None and all(node.id != start_node_id for node in definition.nodes):
            raise TamtreeRunError.of(
                "workflow.invalid_definition",
                f"start node {start_node_id!r} is not in the flow",
                node_id=start_node_id,
            )
        # A past run's recorded outputs stand in for every
        # step the scope does not run. Probed for every step but the start, so
        # the planner can stop its upstream walk at a recorded step.
        recorded: dict[str, dict[str, list[dict[str, object]]]] = {}
        if options.source_run_id and scope != "flow":
            # A step chosen to run again needs no recording.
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
            dev_mode=self._ctx.settings.dev_mode,  # Debugger-friendly timeouts
            #  `$vars`: starting values, so the workflow seeds its state
            # without loading the definition a second time. A variable declared
            # without a default starts as None, which is what an unwritten
            # variable reads as anyway.
            # A fixture's variables, or a past run's
            # snapshot before the scope's start, overlay the defaults.
            variable_defaults={
                **{spec.name: spec.default for spec in definition.variables},
                **options.variables,
            },
            callbacks=await self._has_callback(run),
        )

    async def _has_callback(self, run: RunInput) -> bool:
        """Whether this run's edges are delivered anywhere. A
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
        """One `PlanNode` for the workflow. A crew-as-node
        resolves its referenced crew flow to the currently published version
        and its queue here, so the workflow starts the child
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
            # Clamped here, in the activity, so the workflow schedules from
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

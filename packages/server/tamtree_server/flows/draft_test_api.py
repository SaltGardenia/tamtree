"""Studio flow surface: draft test runs, the run plan, node previews and the Step Workbench's test-
step.
"""

import logging
from collections.abc import Mapping
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import (
    PipelineWorkflow,
    RunInput,
    RunOptions,
    ScopedPlan,
    StepTestOutcome,
    StepTestRun,
    StepTestWorkflow,
    draft_definition_key,
    pin_output_doc,
    run_options_key,
    step_output_key,
    trigger_input_key,
)
from tamtree_engine.step_overrides import apply_step_overrides
from tamtree_kernel import FlowDefinition, PluginRegistry, WorkspaceContext
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import TargetDescribing

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.authz import (
    MaybeAuthzDep,
)
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.code.run import (
    build_editor_scope,
)
from tamtree_server.evals.case_fixture import fixture_mocks, fixture_overrides, load_case_fixture
from tamtree_server.flows.expression_preview import PreviewIn, PreviewOut, preview_fields
from tamtree_server.flows.expression_preview import item_json as preview_item_json
from tamtree_server.flows.refs import check_flow_references
from tamtree_server.flows.step_test import (
    EPHEMERAL_ROLES,
    StepTestIn,
    StepTestOut,
    StepTestStepOut,
    ancestor_ids,
    stage_step_test,
)
from tamtree_server.flows.studio_shared import (
    _STEP_TEST_TIMEOUT,
    _check_code_run_rate,
    _code_run_scope,
    _fetch_flow,
)
from tamtree_server.models.usage_ledger import (
    NS_STEP_TEST,
    record_usage,
)
from tamtree_server.models.usage_ledger import node_id as node_id_for
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.runs.api import StudioRunOut, _fetch_run, _studio_run_out, get_run_definition
from tamtree_server.runs.child_flows import unpublished_child_flows, unpublished_children_message
from tamtree_server.runs.plan import (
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
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run, start_run
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
    V1Deps,
    _check_skill_attachments,
    check_budget,
    check_compute_entitlements,
    check_concurrency,
    validate_definition_for_workspace,
)

draft_test_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

_tx = workspace_tx

logger = logging.getLogger(__name__)


class StudioTestRunIn(BaseModel):
    """Optional test-run body: run from this node instead of the whole
    flow — everything upstream must be covered by pinned outputs. `simulate`
    is the editor "Preview run": the same mode eval case runs use —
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
    # `step` runs the start step and whatever unknown
    # upstream feeds it, nothing downstream; `from` ("Continue from here")
    # adds everything downstream. Omitted with a start step means `from`,
    # the old "Run from here".
    scope: Literal["flow", "step", "from"] | None = None
    # 1.3: "Test with run #X": steps the scope does not run take that run's
    # recorded outputs, every port intact, and `$vars` starts from its
    # snapshot. The new run records the lineage (`replay_of_run_id`).
    source_run_id: str | None = None
    # 1.5: `dry_run` is the test mode menu's Dry run — side-effecting
    # steps not in `live` build their request and skip the call, or are
    # refused when they cannot. Off (a plain test run, or Send for real), they
    # run for real, and the run plan names them so the editor confirms first.
    dry_run: bool = False
    live: list[str] = Field(default_factory=list)
    # 4.1: a test case of this flow as the data source — its mocks, trigger
    # items (the run's input), variables and live list.
    case_id: str | None = None
    # The run panel's row choices. `rerun` runs a step although
    # the source run recorded it (or a case pins it); `stop_before` ends the run
    # cleanly before a step after the start.
    rerun: list[str] = Field(default_factory=list)
    stop_before: list[str] = Field(default_factory=list)


class StudioTestRunOut(StudioRunOut):
    """A started editor run plus the plan it runs: every
    step and how it gets its output, the same answer `POST …/run-plan` gives
    before the run is started."""

    plan: list[PlanStepOut] = Field(default_factory=list)


class StudioRunPlanOut(BaseModel):
    plan: list[PlanStepOut]
    # Why the asked-for start can't run without running
    # a step before it (null when it can, or when the run has no start), and
    # every step Start at would gray out with its reason.
    blocked: PlanGateOut | None = None
    starts: list[PlanGateOut] = Field(default_factory=list)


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


def _target_describer(registry: PluginRegistry) -> TargetDescriber:
    """Each node's optional `describe_target(params)` (SDK 2.11.0,
    `TargetDescribing` since 2.16.0), looked up by node type. A node without it,
    or whose hook fails or answers nothing useful, has no target: the editor
    then shows the step's name only. A plugin's bug here must not take the run
    plan down with it, but it is logged, once per node type, so it is found."""
    nodes = registry.nodes()
    failed: set[str] = set()

    def describe(node_type: str, params: Mapping[str, Any]) -> str | None:
        node = nodes.get(node_type)
        if not isinstance(node, TargetDescribing):
            return None
        try:
            target = node.describe_target(params)
        except Exception:
            if node_type not in failed:
                failed.add(node_type)
                logger.warning("describe_target failed for node %s", node_type, exc_info=True)
            return None
        return target if isinstance(target, str) and target.strip() else None

    return describe


def _case_owns_trigger(definition: FlowDefinition, manifests: Mapping[str, Any]) -> FlowDefinition:
    """The draft as a run on a picked test case sees it: without any trigger's
    pin. A trigger's pin holds the values typed on its panel for runs with no
    case picked; once a case is picked, its trigger items (or its "no data")
    are what the run starts with, so the pin must not precomplete the trigger
    in a partial run or ride along anywhere else."""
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
        # A skill scan may have flipped since the draft was saved.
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
    plan it will run. With `gate`, also the run
    panel's gate: whether the start is blocked, and
    which starts are."""
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    start_node_id = body.start_node_id if body is not None else None
    fixture = (
        await load_case_fixture(deps, ctx, flow_id, body.case_id, definition)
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
                mocks=fixture_mocks(fixture, start_node_id) if fixture is not None else None,
                variables=fixture.variables if fixture is not None else None,
                overrides=fixture_overrides(fixture) if fixture is not None else None,
                live=[
                    *(body.live if body is not None else ()),
                    *(fixture.live if fixture is not None else ()),
                ],
                # The client says whether this is a dry run: a plain Run on the
                # Default case is live behind the run plan's confirm,
                # Continue from here and Refresh input send their mode.
                dry_run=body.dry_run if body is not None else False,
                rerun=body.rerun if body is not None else (),
                stop_before=body.stop_before if body is not None else (),
                recorded_out=recorded_ports,
            )
        except RunPlanError as error:
            raise ApiError(error.status, error.code, str(error)) from error
        # What the source run recorded and cost, per step.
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
    # A step reused although it, or its input, changed since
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
                mocks=fixture_mocks(fixture, None) if fixture is not None else {},
                recorded=recorded_ports,
                has_source=has_source,
            )
    return options, plan, steps, (blocked, starts)


@draft_test_router.post("/flows/{flow_id}/run-plan")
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


@draft_test_router.post("/flows/{flow_id}/test-run", status_code=202)
async def test_run(
    flow_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: MaybeAuthzDep,
    body: StudioTestRunIn | None = None,
) -> StudioTestRunOut:
    """Run the draft as it stands (editor test-run). Returns 202
    immediately — the editor follows progress on `GET /api/runs/{id}/stream`.
    With `start_node_id` only that node and its downstream execute
    (`scope="from"`), or only that node and the upstream it needs
    (`scope="step"`); pinned upstream outputs, and with
    `source_run_id` a past run's recorded outputs, are injected as
    pre-completed steps. The response carries the plan the run uses."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")

    flow, definition = await _load_test_draft(deps, ctx, flow_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        # The draft has not been through a publish's check yet.
        await check_flow_references(conn, authz, definition)
    if body is not None and body.case_id is not None:
        definition = _case_owns_trigger(
            definition, {name: impl.manifest for name, impl in deps.registry.nodes().items()}
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # 402 before the run
    await validate_definition_for_workspace(
        definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
    )
    # A draft test-run reaches SubprocessToolRuntime without publishing —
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
        fixture = await load_case_fixture(deps, ctx, flow_id, body.case_id, definition)
        if fixture.trigger is not None:
            await deps.object_store.put_json(
                trigger_input_key(ctx.workspace_id, run_id), {"main": fixture.trigger.items}
            )
    replaying = options.source_run_id is not None and options.resolved_scope != "flow"
    async with _tx(deps, ctx.workspace_id) as conn:
        # 429 in the INSERT's own transaction (advisory-lock exact).
        await check_concurrency(conn, ctx.workspace_id)
        #: a draft test run executes, so it is a trigger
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


# -- Live expression preview -------------------------------


@draft_test_router.post("/flows/{flow_id}/nodes/{node_id}/preview")
async def preview_expressions(
    flow_id: str, node_id: str, body: PreviewIn, ctx: WorkspaceDep, deps: DepsDep
) -> PreviewOut:
    """What each of a step's fields resolves to against one input item,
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
    from tamtree_server.plugins.declarative import resolve_node_manifests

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


# -- Ephemeral Test step -----------------------------------


@draft_test_router.post("/flows/{flow_id}/nodes/{node_id}/test-step")
async def test_step(  # noqa: C901
    flow_id: str,
    node_id: str,
    body: StepTestIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> StepTestOut:
    """Test one step of the draft as edited and answer in the request.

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
        await check_budget(conn, ctx.workspace_id)  # 402 before executing
    await _check_code_run_rate(request, ctx.workspace_id)  # The Run Code cap
    # 4.1/4.2: a test case as the Test with source — its mocks stand in for
    # their steps, its trigger items are the run's input, its variables and
    # live list apply.
    case_fixture = (
        await load_case_fixture(deps, ctx, flow_id, body.source.case_id, definition)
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
                mocks=fixture_mocks(case_fixture, node_id) if case_fixture is not None else None,
                variables=case_fixture.variables if case_fixture is not None else None,
                overrides=fixture_overrides(case_fixture) if case_fixture is not None else None,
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

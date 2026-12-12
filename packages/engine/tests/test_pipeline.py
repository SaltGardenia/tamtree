"""P1.5 acceptance: replay test (no nondeterminism error on re-execution of
recorded history); error-path matrix (stop/continue/error_output x
retry_on_fail); Wait node advances via time-skipping; a >2 MB item payload
flows through refs without workflow failure."""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryObjectStore,
    PipelineActivities,
    PipelineWorkflow,
    RunInput,
    RunOutput,
    RuntimeContext,
    step_output_key,
)
from tamtree_engine.activities.pipeline import (
    _authoring_run_error,
    _bag_line,
    _step_complete_event,
    _step_error_bag,
    _wait_until,
)
from tamtree_engine.expressions import ExpressionError
from tamtree_engine.models import DeliveryRequest, EmitOutputInput, FinalizeRunInput
from tamtree_engine.temporal import _WORKFLOW_RUNNER, create_worker
from tamtree_engine.workflows import _run_error
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.errors import ErrorCategory, RunError
from tamtree_kernel.flowdef import NodeInstance
from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest, StepExecutionError
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

BLOB_BYTES = 3_000_000  # > the 2 MB gRPC payload limit (§6.2)


def _manifest(**overrides: Any) -> NodeManifest:
    base: dict[str, Any] = {
        "display_name": "Test",
        "description": "test node",
        "category": "test",
        "kind": "action",
        "inputs": [{"name": "main"}],
        "outputs": [{"name": "main"}],
        "params": [],
    }
    return NodeManifest.model_validate(base | overrides)


class EmitNode:
    manifest: ClassVar[NodeManifest] = _manifest(
        name="test.emit",
        kind="trigger",
        inputs=[],
        params=[{"name": "value", "label": "Value", "type": "string"}],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": [Item.model_validate({"json": {"value": ctx.param("value")}})]}


class TemplateNode:
    manifest: ClassVar[NodeManifest] = _manifest(
        name="test.template",
        params=[{"name": "text", "label": "Text", "type": "string"}],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": [Item.model_validate({"json": {"text": ctx.param("text")}})]}


class ForkNode:
    """A step with named outputs and no `main` — an If's shape, without importing
    one (the kernel knows no concrete node package, §20.2 rule 4).

    It emits on `true` only, so `false` never reaches the stored output doc.
    That absence is the case `_load_node_items` seeds the declared ports for:
    from the doc alone, a branch that received nothing and a branch that does
    not exist are indistinguishable, and they must resolve differently.
    """

    manifest: ClassVar[NodeManifest] = _manifest(
        name="test.fork",
        kind="trigger",
        inputs=[],
        outputs=[{"name": "true"}, {"name": "false"}],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"true": [Item.model_validate({"json": {"value": "Ada"}})]}


class BigNode:
    manifest: ClassVar[NodeManifest] = _manifest(name="test.big", kind="trigger", inputs=[])

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": [Item.model_validate({"json": {"blob": "x" * BLOB_BYTES}})]}


class FailNode:
    manifest: ClassVar[NodeManifest] = _manifest(
        name="test.fail",
        outputs=[{"name": "main"}, {"name": "error", "type": "error"}],
    )
    attempts: ClassVar[int] = 0
    #: What it raises. A bare `RuntimeError` is a fault with no owner declared —
    #: the boundary sanitizes it. Swapped for `StepExecutionError` by the tests
    #: that care about the difference; reset between tests like `attempts`.
    raises: ClassVar[type[Exception]] = RuntimeError
    #: Reported before raising when set — a function that rejected its input
    #: and said why (C1).
    findings: ClassVar[list[dict[str, Any]] | None] = None

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        FailNode.attempts += 1
        if FailNode.findings is not None:
            ctx.report_findings(FailNode.findings)
        raise FailNode.raises("boom")


class CaptureNode:
    manifest: ClassVar[NodeManifest] = _manifest(name="test.capture")
    received: ClassVar[dict[str, list[Item]]] = {}

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items()
        CaptureNode.received[ctx.node_id] = items
        return {"main": items}


class WaitNode:
    """Manifest-only: Wait nodes are durable timers (§6.3) and never execute."""

    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.wait",
        params=[
            {
                "name": "mode",
                "label": "Wait",
                "type": "options",
                "options": [{"value": "duration", "label": "For a duration"}],
            },
            {"name": "seconds", "label": "Seconds", "type": "number"},
            {"name": "until", "label": "Until", "type": "string"},
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        raise AssertionError("wait nodes never execute as activities")


class VarWriteNode:
    """Writes one workflow variable (§6.7) from an expression-resolved param —
    stands in for `tamtree.set_variable`, which lives in the nodes package the
    kernel may not import (§20.2 rule 4)."""

    manifest: ClassVar[NodeManifest] = _manifest(
        name="test.var_write",
        params=[
            {"name": "name", "label": "Name", "type": "string"},
            {"name": "value", "label": "Value", "type": "string"},
        ],
    )
    attempts: ClassVar[int] = 0
    fail_first: ClassVar[bool] = False

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        VarWriteNode.attempts += 1
        ctx.set_variable(str(ctx.param("name")), ctx.param("value"))
        if VarWriteNode.fail_first and VarWriteNode.attempts == 1:
            # The write is already buffered — this is what proves a failed
            # attempt reports nothing, rather than reporting and being undone.
            raise RuntimeError("first attempt fails")
        return {"main": ctx.input_items()}


class VarReadNode:
    """Records the variables it was dispatched with, and what an expression
    over them resolves to."""

    manifest: ClassVar[NodeManifest] = _manifest(
        name="test.var_read",
        params=[{"name": "text", "label": "Text", "type": "string"}],
    )
    seen: ClassVar[dict[str, dict[str, Any]]] = {}
    resolved: ClassVar[dict[str, Any]] = {}

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        VarReadNode.seen[ctx.node_id] = ctx.variables()
        VarReadNode.resolved[ctx.node_id] = ctx.param("text")
        return {"main": ctx.input_items()}


class CrewNode:
    """Manifest-only until P4.9 (crew-as-node child workflow)."""

    manifest: ClassVar[NodeManifest] = _manifest(name="tamtree.crew")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        raise AssertionError("crew nodes run as child workflows, not activities")


class CrewLeadNode:
    """Stands in for the real `tamtree.agent`: an `ai_root` crew lead, which
    `plan_workflow` must refuse to plan into a pipeline (it only runs through
    the harness, never as an activity)."""

    manifest: ClassVar[NodeManifest] = _manifest(name="tamtree.agent", kind="ai_root")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        raise AssertionError("a crew lead is refused at plan time, never dispatched")


class AiStepNode:
    """A single-call `ai_root` step (LLM Chat, Agent step, …) — legal in a
    pipeline, so the crew-lead refusal must not catch it."""

    manifest: ClassVar[NodeManifest] = _manifest(name="test.ai_step", kind="ai_root")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items()}


class StaticFlowProvider:
    def __init__(self) -> None:
        self.flows: dict[tuple[str, int], FlowDefinition] = {}

    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition:
        return self.flows[(flow_id, flow_version)]

    async def resolve_published(self, workspace_id: str, flow_id: str) -> Any | None:
        versions = [v for (fid, v) in self.flows if fid == flow_id]
        if not versions:
            return None
        from tamtree_engine import PublishedFlow

        return PublishedFlow(version=max(versions), task_queue="tq-default")


class SpyDeliverer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []

    async def deliver(self, run_id: str, idempotency_key: str, payload: Any) -> None:
        self.calls.append((run_id, idempotency_key, payload))


def _flow(
    nodes: list[dict[str, Any]],
    connections: list[dict[str, Any]],
    order: list[str],
    variables: list[dict[str, Any]] | None = None,
) -> FlowDefinition:
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [{"position": (0.0, 0.0)} | node for node in nodes],
            "connections": connections,
            "nodes_in_order": order,
            **({"variables": variables} if variables else {}),
        }
    )


def _runtime(definition: FlowDefinition) -> tuple[RuntimeContext, InMemoryObjectStore]:
    registry = PluginRegistry()
    for impl in (
        EmitNode(),
        TemplateNode(),
        ForkNode(),
        BigNode(),
        FailNode(),
        CaptureNode(),
        VarWriteNode(),
        VarReadNode(),
        WaitNode(),
        CrewNode(),
        CrewLeadNode(),
        AiStepNode(),
    ):
        registry.register(GROUP_NODES, impl.manifest.name, impl, plugin="test-plugin")
    provider = StaticFlowProvider()
    provider.flows[("flow-1", 1)] = definition
    store = InMemoryObjectStore()
    ctx = RuntimeContext(
        registry=registry, settings=EngineSettings(), object_store=store, flows=provider
    )
    return ctx, store


@pytest.fixture(scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture
def client(env: WorkflowEnvironment) -> Client:
    return env.client


@pytest.fixture(autouse=True)
def _reset_test_nodes() -> None:
    FailNode.attempts = 0
    FailNode.raises = RuntimeError
    FailNode.findings = None
    CaptureNode.received = {}
    VarWriteNode.attempts = 0
    VarWriteNode.fail_first = False
    VarReadNode.seen = {}
    VarReadNode.resolved = {}


def _run_input(run_id: str) -> RunInput:
    return RunInput(run_id=run_id, flow_id="flow-1", flow_version=1, workspace_id="ws-1")


LINEAR_FLOW = _flow(
    nodes=[
        {"id": "emit", "type": "test.emit", "params": {"value": "Ada"}},
        {
            "id": "template",
            "type": "test.template",
            "params": {"text": "Hello {{ $json['value'] }} ({{ $node('emit').json['value'] }})"},
        },
        {"id": "capture", "type": "test.capture"},
    ],
    connections=[
        {"from_node": "emit", "to_node": "template"},
        {"from_node": "template", "to_node": "capture"},
    ],
    order=["emit", "template", "capture"],
)


async def test_linear_flow_resolves_expressions_and_passes_items_by_ref(client: Client) -> None:
    ctx, store = _runtime(LINEAR_FLOW)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-linear"),
            id="wf-run-linear",
            task_queue=TQ_DEFAULT,
        )
    assert result == RunOutput(run_id="run-linear", status="succeeded")
    captured = CaptureNode.received["capture"]
    assert [item.json_ for item in captured] == [{"text": "Hello Ada (Ada)"}]
    doc = await store.get_json(step_output_key("ws-1", "run-linear", "template"))
    assert doc == {"main": [{"json": {"text": "Hello Ada (Ada)"}, "binary": None}]}


async def test_a_step_without_node_refs_reads_only_its_own_inputs(client: Client) -> None:
    """`$node(...)` sources are every other node's output doc, so they are
    loaded only for a step whose params mention `$node`. Here no step does:
    each upstream doc is read once, by the step it feeds, and never again."""
    definition = _flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "Ada"}},
            {"id": "template", "type": "test.template", "params": {"text": "{{ $json['value'] }}"}},
            {"id": "capture", "type": "test.capture"},
        ],
        connections=[
            {"from_node": "emit", "to_node": "template"},
            {"from_node": "template", "to_node": "capture"},
        ],
        order=["emit", "template", "capture"],
    )
    ctx, store = _runtime(definition)
    reads: list[str] = []
    get_json = store.get_json

    async def counting_get_json(key: str) -> Any:
        reads.append(key)
        return await get_json(key)

    store.get_json = counting_get_json  # type: ignore[method-assign]
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-no-node-refs"),
            id="wf-run-no-node-refs",
            task_queue=TQ_DEFAULT,
        )
    assert result == RunOutput(run_id="run-no-node-refs", status="succeeded")
    assert [item.json_ for item in CaptureNode.received["capture"]] == [{"text": "Ada"}]
    for node_id in ("emit", "template", "capture"):
        key = step_output_key("ws-1", "run-no-node-refs", node_id)
        assert reads.count(key) <= 1, (node_id, reads)


BRANCH_FLOW = _flow(
    nodes=[
        {"id": "fork", "type": "test.fork", "params": {}},
        {
            "id": "template",
            "type": "test.template",
            "params": {
                "text": "{{ $node('fork', 'true').json['value'] }}"
                " took {{ len($node('fork', 'false').items) }}"
            },
        },
    ],
    connections=[{"from_node": "fork", "from_port": "true", "to_node": "template"}],
    order=["fork", "template"],
)


async def test_a_branch_is_readable_by_name_and_an_empty_one_is_empty(client: Client) -> None:
    """`$node("fork", "true")` reaches the branch, and `"false"` — declared,
    never written — is `[]` rather than an error. The step reading them hangs
    off `true`, which is deliberate: `$node()` reaches every ancestor's output
    regardless of wiring, and that is as true per-port as it is per-node."""
    ctx, store = _runtime(BRANCH_FLOW)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-branch"),
            id="wf-run-branch",
            task_queue=TQ_DEFAULT,
        )
    assert result == RunOutput(run_id="run-branch", status="succeeded")
    doc = await store.get_json(step_output_key("ws-1", "run-branch", "template"))
    assert doc == {"main": [{"json": {"text": "Ada took 0"}, "binary": None}]}


async def test_replay_recorded_history_is_deterministic(client: Client) -> None:
    ctx, _ = _runtime(LINEAR_FLOW)
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            PipelineWorkflow.run,
            _run_input("run-replay"),
            id="wf-run-replay",
            task_queue=TQ_DEFAULT,
        )
        await handle.result()
        history = await handle.fetch_history()
    replayer = Replayer(
        workflows=[PipelineWorkflow],
        data_converter=pydantic_data_converter,
        workflow_runner=_WORKFLOW_RUNNER,
    )
    await replayer.replay_workflow(history)  # raises on nondeterminism


def _fail_flow(on_error: str, retry_on_fail: bool, max_retries: int = 2) -> FlowDefinition:
    return _flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "x"}},
            {
                "id": "fail",
                "type": "test.fail",
                "settings": {
                    "on_error": on_error,
                    "retry_on_fail": retry_on_fail,
                    "max_retries": max_retries,
                },
            },
            {"id": "after_main", "type": "test.capture"},
            {"id": "after_error", "type": "test.capture"},
        ],
        connections=[
            {"from_node": "emit", "to_node": "fail"},
            {"from_node": "fail", "from_port": "main", "to_node": "after_main"},
            {"from_node": "fail", "from_port": "error", "to_node": "after_error"},
        ],
        order=["emit", "fail", "after_main", "after_error"],
    )


@pytest.mark.parametrize(("retry_on_fail", "expected_attempts"), [(False, 1), (True, 3)])
@pytest.mark.parametrize("on_error", ["stop", "continue", "error_output"])
async def test_error_path_matrix(
    client: Client, on_error: str, retry_on_fail: bool, expected_attempts: int
) -> None:
    ctx, _ = _runtime(_fail_flow(on_error, retry_on_fail))
    run_id = f"run-{on_error}-{retry_on_fail}"
    async with create_worker(client, ctx, TQ_DEFAULT):
        if on_error == "stop":
            with pytest.raises(WorkflowFailureError):
                await client.execute_workflow(
                    PipelineWorkflow.run,
                    _run_input(run_id),
                    id=f"wf-{run_id}",
                    task_queue=TQ_DEFAULT,
                )
        else:
            result = await client.execute_workflow(
                PipelineWorkflow.run,
                _run_input(run_id),
                id=f"wf-{run_id}",
                task_queue=TQ_DEFAULT,
            )
            assert result.status == "succeeded"

    assert FailNode.attempts == expected_attempts
    if on_error == "stop":
        assert CaptureNode.received == {}  # nothing downstream ran
    else:
        taken, pruned = (
            ("after_main", "after_error")
            if on_error == "continue"
            else ("after_error", "after_main")
        )
        assert pruned not in CaptureNode.received
        (item,) = CaptureNode.received[taken]
        assert item.json_["error"]["code"] == "RuntimeError"
        assert item.json_["error"]["message"] == "boom"
        # No findings reported: the item keeps the shape it always had (C1).
        assert "findings" not in item.json_


@pytest.mark.parametrize("on_error", ["continue", "error_output"])
async def test_a_rejection_s_findings_ride_on_the_error_item(client: Client, on_error: str) -> None:
    """C1: the branch that handles a failure gets *what* was wrong, not only
    that it failed — enough to send a revise request back upstream."""
    FailNode.raises = _Rejected
    FailNode.findings = [
        {"level": "warning", "message": "beat b3 runs long"},
        {
            "level": "error",
            "message": "june leaves the safe area",
            "path": "items[0].json.beats[10]",
        },
    ]
    ctx, _ = _runtime(_fail_flow(on_error, retry_on_fail=True))
    run_id = f"run-findings-{on_error}"
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run, _run_input(run_id), id=f"wf-{run_id}", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    taken = "after_main" if on_error == "continue" else "after_error"
    (item,) = CaptureNode.received[taken]
    assert item.json_["error"] == {"code": "_Rejected", "message": "boom"}
    # Capped on the way (errors first), the same list the step row stores.
    assert [f["message"] for f in item.json_["findings"]] == [
        "june leaves the safe area",
        "beat b3 runs long",
    ]
    assert item.json_["findings"][0]["path"] == "items[0].json.beats[10]"


def _find_application_error(err: BaseException) -> ApplicationError | None:
    """Walk a Temporal failure's `.cause` chain to the underlying node error."""
    seen: set[int] = set()
    current: BaseException | None = err
    while current is not None and id(current) not in seen:
        if isinstance(current, ApplicationError):
            return current
        seen.add(id(current))
        current = getattr(current, "cause", None) or current.__cause__
    return None


async def test_node_failure_surfaces_benign(client: Client) -> None:
    """A failing node's activity error is tagged BENIGN so Temporal logs it at
    DEBUG, not WARNING+traceback — one user's flaky node can't flood the worker
    log — while the run still fails and carries the node's error (type kept)."""
    ctx, _ = _runtime(_fail_flow("stop", retry_on_fail=False))
    async with create_worker(client, ctx, TQ_DEFAULT):
        with pytest.raises(WorkflowFailureError) as exc:
            await client.execute_workflow(
                PipelineWorkflow.run,
                _run_input("run-benign"),
                id="wf-run-benign",
                task_queue=TQ_DEFAULT,
            )
    app_error = _find_application_error(exc.value)
    assert app_error is not None
    assert app_error.type == "RuntimeError"  # class name preserved for EXPR_ERROR mapping
    assert app_error.category == ApplicationErrorCategory.BENIGN


class TestExpressionFailureReachesTheAuthor:
    """A §6.7 expression that does not work out is the author's configuration,
    and every surface has to say so.

    Before this, a node error carried no classified `RunError`, so the
    workflow's `_run_error` found nothing in the chain and fell back to
    `platform.unexpected` — the run banner then told the author "your workflow
    is not the cause" about a typo in their own parameter, and sanitized away
    the one sentence that said which one.
    """

    def error(self) -> ExpressionError:
        return ExpressionError(
            "$json['data'] is empty (null), so ['items'] cannot be read from it",
            "$json['data']['items']",
            field="url",
            hint="Check that an earlier step actually produces $json['data'].",
        )

    def test_step_error_bag_keeps_the_pieces_apart(self) -> None:
        bag = _step_error_bag(self.error())
        assert bag["code"] == "EXPR_ERROR"
        assert bag["field"] == "url"
        assert bag["expression"] == "$json['data']['items']"
        assert bag["hint"]
        # The sentence alone — the run page adds the coordinates itself from
        # the fields beside it, so it must not repeat them.
        assert bag["message"].startswith("$json['data'] is empty")

    def test_other_node_errors_keep_the_shape_they_always_had(self) -> None:
        assert _step_error_bag(RuntimeError("boom")) == {
            "code": "RuntimeError",
            "message": "boom",
        }

    def test_run_banner_blames_the_workflow_and_names_the_parameter(self) -> None:
        # The wiring end to end: what `_execute_step` attaches is what the
        # workflow rehydrates and writes to `runs.error`.
        raised = ApplicationError(
            "irrelevant",
            *_authoring_run_error(self.error(), "fetch"),
            type="ExpressionError",
        )
        failure = _run_error(raised)
        assert failure.code == "workflow.invalid_expression"
        assert failure.category is ErrorCategory.WORKFLOW  # not platform: their fix
        assert failure.retryable is False
        assert failure.node_id == "fetch"
        assert failure.field == "url"
        # `workflow` category shows the worker's sentence verbatim, so it has to
        # be the whole story on its own.
        assert "The 'url' parameter" in failure.message
        assert "NoneType" not in failure.message

    def test_a_plain_node_error_is_left_to_the_boundary(self) -> None:
        assert _authoring_run_error(RuntimeError("boom"), "fetch") == ()

    def test_a_misconfigured_node_blames_the_workflow_too(self) -> None:
        """An empty Code step used to banner as `platform.unexpected` — "not
        caused by your workflow configuration" over a blank required box."""
        from tamtree_plugin_sdk import NodeConfigurationError

        raised = ApplicationError(
            "irrelevant",
            *_authoring_run_error(
                NodeConfigurationError("This Code step has no code to run"), "code_1"
            ),
            type="NodeConfigurationError",
        )
        failure = _run_error(raised)
        assert failure.code == "workflow.invalid_definition"
        assert failure.category is ErrorCategory.WORKFLOW
        assert failure.retryable is False
        assert failure.node_id == "code_1"
        # `workflow` keeps the node's own sentence; `platform` would have
        # replaced it with the apology.
        assert failure.message == "This Code step has no code to run"

    async def test_a_real_run_carries_it_all_the_way_out(self, client: Client) -> None:
        """The reported bug, run for real: a path whose middle step is absent.

        Worth an end-to-end run and not just the unit tests above because the
        pieces cross two serialization boundaries on their way to the run page,
        and it is the classification surviving Temporal's converter — not the
        wording — that decides whether the author is told to fix their
        parameter or to open a support ticket.
        """
        flow = _flow(
            nodes=[
                {"id": "emit", "type": "test.emit", "params": {"value": "x"}},
                {
                    "id": "template",
                    "type": "test.template",
                    "params": {"text": "{{ $json['missing']['deeper'] }}"},
                    "settings": {"on_error": "stop", "retry_on_fail": False},
                },
            ],
            connections=[{"from_node": "emit", "to_node": "template"}],
            order=["emit", "template"],
        )
        ctx, _ = _runtime(flow)
        async with create_worker(client, ctx, TQ_DEFAULT):
            out = await client.execute_workflow(
                PipelineWorkflow.run,
                _run_input("run-expr"),
                id="wf-run-expr",
                task_queue=TQ_DEFAULT,
            )
        assert out.status == "failed"
        assert out.failed_node_id == "template"
        failure = out.run_error
        assert failure is not None
        # The blame the run banner reads. `workflow`, so the banner says "fix it
        # and run again" and shows the sentence — where `platform` would have
        # apologised for an outage and replaced it with a support reference.
        assert failure.code == "workflow.invalid_expression"
        assert failure.category is ErrorCategory.WORKFLOW
        assert failure.retryable is False
        assert failure.field == "text"  # the parameter the editor should open
        assert "The 'text' parameter" in failure.message
        assert "$json['missing'] is empty (null)" in failure.message
        assert "NoneType" not in failure.message


class _ReportedError(StepExecutionError):
    """Any node error that reports its own structure — a Code step's
    `CodeNodeError` is one. Local, because the engine must not import nodes."""

    def as_node_error(self) -> dict[str, object]:
        return {
            "code": "CodeNodeError",
            "message": str(self),
            "line": 12,
            "code_hash": "0a1b2c3d",
            "field": None,
        }


class _Rejected(StepExecutionError):
    """A step error whose node knows a retry won't help (2.8.0)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=False, code="check-failed")


class TestAStepErrorThatReportsItsOwnStructure:
    """`_step_error_bag` asks for `as_node_error()`, not for `ExpressionError` by
    name — so a Code step's failure line reaches the step row as a field."""

    def test_its_fields_land_in_the_bag_stringified(self) -> None:
        assert _step_error_bag(_ReportedError("Code node failed: KeyError: 'k'")) == {
            "code": "CodeNodeError",
            "message": "Code node failed: KeyError: 'k'",
            # Stringified like everything else in the bag; a missing value is
            # dropped rather than written as "None".
            "line": "12",
            "code_hash": "0a1b2c3d",
        }

    def test_the_line_goes_back_on_the_wire_as_an_int(self) -> None:
        assert _bag_line({"line": "12"}) == 12
        assert _bag_line({"message": "no line"}) is None
        assert _bag_line({"line": "twelve"}) is None
        assert _bag_line({"line": "-3"}) is None

    def test_a_failed_step_complete_carries_the_line_and_the_code_it_ran(self) -> None:
        event = _step_complete_event(
            "run", "code_1", "failed", 5, output_ref=None, error_line=12, code_hash="0a1b2c3d"
        )
        assert (event.error_line, event.code_hash) == (12, "0a1b2c3d")

    def test_every_other_step_complete_carries_neither(self) -> None:
        event = _step_complete_event("run", "code_1", "succeeded", 5, output_ref=None)
        assert (event.error_line, event.code_hash) == (None, None)


class TestAStepThatRanAndFailedReachesTheAuthorToo:
    """The other half of the same bug, found on a cluster: an App step whose
    tenant-authored code raised `ValueError` bannered as `platform.unexpected`
    — *"An internal error occurred while running this workflow. This is not
    caused by your workflow configuration"* — over a line the tenant wrote.

    The message existed and was correct; it just never left the step row. A
    code-family node signalled "this ran and went wrong" with a bare
    `RuntimeError`, which is indistinguishable from a fault of ours, so the
    boundary did the safe thing and sanitized it. `StepExecutionError` is the
    node saying whose failure it is — and, unlike the two shapes above, it
    stays retryable, because blame and retryability are different questions.
    """

    def test_the_banner_carries_the_step_s_own_sentence(self) -> None:
        raised = ApplicationError(
            "irrelevant",
            *_authoring_run_error(
                StepExecutionError("Code node failed: KeyError: 'name'"), "code_1"
            ),
            type="StepExecutionError",
        )
        failure = _run_error(raised)
        assert failure.code == "workflow.step_failed"
        assert failure.category is ErrorCategory.WORKFLOW  # not platform: their code
        assert failure.node_id == "code_1"
        assert failure.message == "Code node failed: KeyError: 'name'"

    def test_a_bare_runtime_error_is_still_the_boundary_s(self) -> None:
        """The narrowness is the point. A node that has not declared the failure
        the author's keeps the sanitized banner and the `ERR-` ref, which is
        what `platform.unexpected` is for."""
        assert _authoring_run_error(RuntimeError("boom"), "fetch") == ()

    async def test_it_is_classified_without_becoming_non_retryable(self, client: Client) -> None:
        """The regression this pairs with: `NodeConfigurationError` earned its
        classification *and* a non-retryable flag, and copying that wholesale
        would have silently taken the retry budget away from every failing Code
        step. Three attempts, same as the bare `RuntimeError` case in
        `test_error_path_matrix` — and the classified banner on the way out.

        It also picks up the *other* half of §6.14, which is the reason this
        test reads differently from `test_node_failure_surfaces_benign` above
        it: **tenant faults complete the workflow; only ours fail it.** The
        same flow raising a bare `RuntimeError` ends in a
        `WorkflowFailureError`, because an unclassified fault is ours by
        default. Classified as `workflow`, the workflow *completes* and says
        the run failed — so a `KeyError` in someone's Code step stops counting
        toward the failed-workflow metric an operator alerts on. That is a real
        behaviour change and it is the specified one.
        """
        FailNode.raises = StepExecutionError
        ctx, _ = _runtime(_fail_flow("stop", retry_on_fail=True))
        async with create_worker(client, ctx, TQ_DEFAULT):
            out = await client.execute_workflow(
                PipelineWorkflow.run,
                _run_input("run-step-failed"),
                id="wf-run-step-failed",
                task_queue=TQ_DEFAULT,
            )
        assert FailNode.attempts == 3  # the author's retry budget, untouched
        assert out.status == "failed"
        assert out.failed_node_id == "fail"
        failure = out.run_error
        assert failure is not None
        assert failure.code == "workflow.step_failed"
        assert failure.category is ErrorCategory.WORKFLOW
        assert failure.message == "boom"

    async def test_a_node_that_says_a_retry_won_t_help_fails_first_time(
        self, client: Client
    ) -> None:
        """2.8.0: `retryable=False` is the node passing on the other side's word
        — a Cloud Function that rejected its input. Same banner, one attempt."""
        FailNode.raises = _Rejected
        ctx, _ = _runtime(_fail_flow("stop", retry_on_fail=True))
        async with create_worker(client, ctx, TQ_DEFAULT):
            out = await client.execute_workflow(
                PipelineWorkflow.run,
                _run_input("run-step-rejected"),
                id="wf-run-step-rejected",
                task_queue=TQ_DEFAULT,
            )
        assert FailNode.attempts == 1
        assert out.status == "failed"
        failure = out.run_error
        assert failure is not None
        assert failure.code == "workflow.step_failed"
        assert failure.message == "boom"

    def test_the_reported_code_and_retryable_reach_the_step_bag(self) -> None:
        assert _step_error_bag(_Rejected("boom")) == {
            "code": "_Rejected",
            "message": "boom",
            "reported_code": "check-failed",
            "retryable": "false",
        }
        # A plain one adds neither, so every existing bag reads as before.
        assert _step_error_bag(StepExecutionError("boom")) == {
            "code": "StepExecutionError",
            "message": "boom",
        }


async def test_wait_node_is_durable_timer_and_passes_items_through(client: Client) -> None:
    flow = _flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "later"}},
            {"id": "pause", "type": "tamtree.wait", "params": {"seconds": 3600}},
            {"id": "capture", "type": "test.capture"},
        ],
        connections=[
            {"from_node": "emit", "to_node": "pause"},
            {"from_node": "pause", "to_node": "capture"},
        ],
        order=["emit", "pause", "capture"],
    )
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-wait"),
            id="wf-run-wait",
            task_queue=TQ_DEFAULT,
        )  # the hour-long timer is skipped instantly by the test server
    assert result.status == "succeeded"
    (item,) = CaptureNode.received["capture"]
    assert item.json_ == {"value": "later"}


def _wait_until_flow(until: Any, node_id: str = "pause") -> FlowDefinition:
    return _flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "later"}},
            {"id": node_id, "type": "tamtree.wait", "params": {"mode": "until", "until": until}},
            {"id": "capture", "type": "test.capture"},
        ],
        connections=[
            {"from_node": "emit", "to_node": node_id},
            {"from_node": node_id, "to_node": "capture"},
        ],
        order=["emit", node_id, "capture"],
    )


async def _timer_delays(handle: Any) -> list[timedelta]:
    """Every durable timer this run started, read off its own history.

    The shared time-skipping server advances its clock on its own between
    tests, so history — not the clock — is what says whether the workflow
    actually slept."""
    return [
        event.timer_started_event_attributes.start_to_fire_timeout.ToTimedelta()
        async for event in handle.fetch_history_events()
        if event.HasField("timer_started_event_attributes")
    ]


async def test_wait_until_sleeps_to_the_target_moment(
    client: Client, env: WorkflowEnvironment
) -> None:
    """§6.6's second Wait shape: the timer runs to a moment, not for a length."""
    target = await env.get_current_time() + timedelta(days=30)
    ctx, _ = _runtime(_wait_until_flow(target.isoformat().replace("+00:00", "Z")))
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            PipelineWorkflow.run,
            _run_input("run-wait-until"),
            id="wf-run-wait-until",
            task_queue=TQ_DEFAULT,
        )
        result = await handle.result()  # the month-long timer is skipped instantly
    assert result.status == "succeeded"
    # One durable timer, sized from when the Wait was reached to the target —
    # never longer than the 30 days that separate them.
    (delay,) = await _timer_delays(handle)
    assert timedelta(days=29) < delay <= timedelta(days=30)
    (item,) = CaptureNode.received["capture"]
    assert item.json_ == {"value": "later"}


async def test_wait_until_a_past_moment_does_not_sleep(
    client: Client, env: WorkflowEnvironment
) -> None:
    past = await env.get_current_time() - timedelta(days=1)
    ctx, _ = _runtime(_wait_until_flow(past.isoformat()))
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle = await client.start_workflow(
            PipelineWorkflow.run,
            _run_input("run-wait-past"),
            id="wf-run-wait-past",
            task_queue=TQ_DEFAULT,
        )
        result = await handle.result()
    assert result.status == "succeeded"
    assert await _timer_delays(handle) == []  # no timer at all, not a zero-length one


async def test_wait_until_a_malformed_moment_fails_non_retryably(client: Client) -> None:
    ctx, _ = _runtime(_wait_until_flow("the day after tomorrow"))
    async with create_worker(client, ctx, TQ_DEFAULT):
        with pytest.raises(WorkflowFailureError) as exc:
            await client.execute_workflow(
                PipelineWorkflow.run,
                _run_input("run-wait-bad"),
                id="wf-run-wait-bad",
                task_queue=TQ_DEFAULT,
            )
    app_error = _find_application_error(exc.value)
    assert app_error is not None
    assert app_error.non_retryable
    assert "unreadable 'until' param" in str(app_error)


def test_wait_until_reads_only_until_mode_and_normalises_to_utc() -> None:
    def node(params: dict[str, Any]) -> NodeInstance:
        return NodeInstance.model_validate(
            {"id": "pause", "type": "tamtree.wait", "position": (0.0, 0.0), "params": params}
        )

    # Duration mode leaves it empty, so `wait_seconds` keeps its existing meaning.
    assert _wait_until(node({"seconds": 30})) == ""
    assert _wait_until(node({"mode": "duration", "until": "2026-08-01T09:00:00Z"})) == ""
    # A trailing Z, an explicit offset and a naive value all land on the same UTC moment.
    for written in ("2026-08-01T09:00:00Z", "2026-08-01T11:00:00+02:00", "2026-08-01T09:00:00"):
        assert _wait_until(node({"mode": "until", "until": written})) == "2026-08-01T09:00:00+00:00"
    with pytest.raises(ApplicationError, match="has no 'until' param"):
        _wait_until(node({"mode": "until"}))


async def test_large_payload_flows_through_refs_not_history(client: Client) -> None:
    flow = _flow(
        nodes=[
            {"id": "big", "type": "test.big"},
            {"id": "capture", "type": "test.capture"},
        ],
        connections=[{"from_node": "big", "to_node": "capture"}],
        order=["big", "capture"],
    )
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-big"),
            id="wf-run-big",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "succeeded"
    (item,) = CaptureNode.received["capture"]
    assert len(item.json_["blob"]) == BLOB_BYTES


async def test_crew_node_without_flow_ref_fails_at_plan(client: Client) -> None:
    """A crew-as-node must name the crew flow to run (P4.10b); the happy path
    and cost rollup live in test_nesting.py, which wires a real crew child."""
    flow = _flow(
        nodes=[{"id": "crew", "type": "tamtree.crew"}],  # no crew_flow_id param
        connections=[],
        order=["crew"],
    )
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-crew"),
            id="wf-run-crew",
            task_queue=TQ_DEFAULT,
        )
    # The author's defect, so a failed *run* (D-E9) — not a failed workflow —
    # and the sentence names the missing param rather than "internal error".
    assert result.status == "failed"
    assert result.run_error is not None
    assert result.run_error.code == "workflow.invalid_definition"
    assert "crew_flow_id" in (result.error or "")


async def test_crew_lead_in_pipeline_is_refused_at_plan_time() -> None:
    """The reported failure mode (2026-07-29): an Agent (crew lead) dropped into
    a pipeline used to reach `AgentNode.execute` and raise a generic error the
    step envelope retried to exhaustion. It now fails once, at plan time, in
    plain language — before any step executes."""
    flow = _flow(
        nodes=[
            {"id": "lead", "type": "tamtree.agent"},
            {"id": "capture", "type": "test.capture"},
        ],
        connections=[{"from_node": "lead", "to_node": "capture"}],
        order=["lead", "capture"],
    )
    ctx, _ = _runtime(flow)
    with pytest.raises(ApplicationError) as excinfo:
        await PipelineActivities(ctx).load_execution_plan(_run_input("run-lead"))
    assert excinfo.value.non_retryable
    assert "only runs inside a crew workflow" in str(excinfo.value)
    assert "Agent step" in str(excinfo.value)
    assert CaptureNode.received == {}  # nothing executed


async def test_single_call_ai_root_step_still_plans_in_a_pipeline() -> None:
    """The refusal keys on the crew-lead *type*, not on `kind == "ai_root"` —
    LLM Chat/Classify/Extract/Embed and the Agent step stay legal steps."""
    flow = _flow(
        nodes=[{"id": "chat", "type": "test.ai_step"}],
        connections=[],
        order=["chat"],
    )
    ctx, _ = _runtime(flow)
    plan = await PipelineActivities(ctx).load_execution_plan(_run_input("run-ai-step"))
    assert [(node.id, node.role) for node in plan.nodes] == [("chat", "agent")]


async def test_emit_output_delivers_via_seam_with_idempotency_key() -> None:
    ctx, store = _runtime(LINEAR_FLOW)
    deliverer = SpyDeliverer()
    ctx = RuntimeContext(
        registry=ctx.registry,
        settings=ctx.settings,
        object_store=store,
        flows=ctx.flows,
        deliverer=deliverer,
    )
    activities = PipelineActivities(ctx)
    ref = step_output_key("ws-1", "run-emit", "final")
    await store.put_json(ref, {"main": [{"json": {"ok": True}, "binary": None}]})
    await activities.emit_output(
        EmitOutputInput(
            run=_run_input("run-emit"), output_ref=ref, idempotency_key="run-emit:final"
        )
    )
    # Engine API E1: the engine sends coordinates, not the output body — the
    # deliverer reads the run itself, so it posts what `/v1` would show.
    assert deliverer.calls == [
        (
            "run-emit",
            "run-emit:final",
            DeliveryRequest(event="run.completed", workspace_id="ws-1", flow_id="flow-1"),
        )
    ]


async def test_emit_output_without_deliverer_is_noop() -> None:
    ctx, _ = _runtime(LINEAR_FLOW)
    activities = PipelineActivities(ctx)
    await activities.emit_output(
        EmitOutputInput(run=_run_input("run-noop"), output_ref=None, idempotency_key="k")
    )


async def test_finalize_run_returns_terminal_output() -> None:
    ctx, _ = _runtime(LINEAR_FLOW)
    activities = PipelineActivities(ctx)
    err = RunError.of("workflow.invalid_definition", "boom")
    output = await activities.finalize_run(
        FinalizeRunInput(run=_run_input("run-fin"), status="failed", failed_node_id="n1", error=err)
    )
    assert output == RunOutput(
        run_id="run-fin", status="failed", failed_node_id="n1", error="boom", run_error=err
    )


CREW_NODE_FLOW = _flow(
    nodes=[{"id": "crew", "type": "tamtree.crew"}],
    connections=[],
    order=["crew"],
)


async def test_persist_crew_node_output_attaches_binary_refs() -> None:
    """P14 T6: binary a crew's tools produced (refs only, §6.2) lands on the
    crew node's `main` output item so a downstream Save Asset can persist it."""
    from tamtree_engine.models import PersistCrewNodeOutputInput
    from tamtree_plugin_sdk.items import BinaryRef

    ctx, store = _runtime(CREW_NODE_FLOW)
    activities = PipelineActivities(ctx)
    ref = BinaryRef(
        id="b1",
        file_name="poster.png",
        mime_type="image/png",
        size_bytes=12,
        storage_key="ws/ws-1/binary/b1",
    )
    result = await activities.persist_crew_node_output(
        PersistCrewNodeOutputInput(
            run=_run_input("run-crew-bin"),
            node_id="crew",
            answer="here is your poster",
            binary={"tc1:poster": ref},
        )
    )
    assert result.status == "succeeded"
    doc = await store.get_json(step_output_key("ws-1", "run-crew-bin", "crew"))
    assert doc == {
        "main": [
            {
                "json": {"answer": "here is your poster"},
                "binary": {"tc1:poster": ref.model_dump(mode="json")},
            }
        ]
    }


async def test_persist_crew_node_output_without_binary_stays_text_only() -> None:
    """No binary emitted → the item's `binary` slot stays None (prior shape)."""
    from tamtree_engine.models import PersistCrewNodeOutputInput

    ctx, store = _runtime(CREW_NODE_FLOW)
    activities = PipelineActivities(ctx)
    await activities.persist_crew_node_output(
        PersistCrewNodeOutputInput(
            run=_run_input("run-crew-text"), node_id="crew", answer="plain reply"
        )
    )
    doc = await store.get_json(step_output_key("ws-1", "run-crew-text", "crew"))
    assert doc == {"main": [{"json": {"answer": "plain reply"}, "binary": None}]}


async def test_fetch_poll_failure_is_benign_pollfetcherror() -> None:
    """A user's unreachable poll endpoint is expected fail-soft, so `_fetch_poll`
    tags the ApplicationError BENIGN — Temporal then logs the activity failure at
    DEBUG, not WARNING, so one broken user URL never floods the worker log."""
    base, store = _runtime(LINEAR_FLOW)
    # block_private=True makes a loopback URL deterministically fail egress with
    # no network — the same handler that maps a real DNS/connection failure.
    ctx = RuntimeContext(
        registry=base.registry,
        settings=EngineSettings(egress_block_private=True),
        object_store=store,
        flows=base.flows,
    )
    activities = PipelineActivities(ctx)
    with pytest.raises(ApplicationError) as exc:
        await activities._fetch_poll("ws-1", "http://127.0.0.1/feed", {})
    assert exc.value.type == "PollFetchError"
    assert exc.value.category == ApplicationErrorCategory.BENIGN


# -- pinned data + partial execution (P3.4) -----------------------------------


def _pin(json_: dict[str, Any]) -> list[Item]:
    return [Item.model_validate({"json": json_})]


async def _start_draft_run(
    store: InMemoryObjectStore,
    definition: FlowDefinition,
    run_id: str,
    start_node_id: str,
) -> RunInput:
    """Stage what the studio API persists for a run-from-node draft run."""
    from tamtree_engine import draft_definition_key, run_options_key

    await store.put_json(
        draft_definition_key("ws-1", run_id),
        definition.model_dump(mode="json", by_alias=True),
    )
    await store.put_json(run_options_key("ws-1", run_id), {"start_node_id": start_node_id})
    return RunInput(run_id=run_id, flow_id="flow-1", flow_version=0, workspace_id="ws-1")


async def test_pinned_node_is_precompleted_not_executed(client: Client) -> None:
    definition = LINEAR_FLOW.model_copy(
        update={"pinned_data": {"template": _pin({"text": "Pinned"})}}
    )
    ctx, store = _runtime(definition)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-pinned"),
            id="wf-run-pinned",
            task_queue=TQ_DEFAULT,
        )
    assert result == RunOutput(run_id="run-pinned", status="succeeded")
    # The output doc is the pin — had the node executed it would say "Hello Ada (Ada)".
    doc = await store.get_json(step_output_key("ws-1", "run-pinned", "template"))
    assert doc == {"main": [{"json": {"text": "Pinned"}, "binary": None}]}
    captured = CaptureNode.received["capture"]
    assert [item.json_ for item in captured] == [{"text": "Pinned"}]


async def test_a_pinned_trigger_still_runs_on_a_whole_flow_run(client: Client) -> None:
    """The trigger's pin is the editor's *test data*, delivered as the run's
    input — so on a whole-flow run the trigger executes and passes that input
    through, rather than being precompleted from the pin as well. Two routes
    carrying the same bytes is two answers to "how did the payload get in", and
    a precompleted step reports `duration_ms=0` with no `items_in`."""
    definition = LINEAR_FLOW.model_copy(update={"pinned_data": {"emit": _pin({"value": "Pinned"})}})
    ctx, store = _runtime(definition)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-pinned-trigger"),
            id="wf-run-pinned-trigger",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "succeeded"
    doc = await store.get_json(step_output_key("ws-1", "run-pinned-trigger", "emit"))
    assert doc == {"main": [{"json": {"value": "Ada"}, "binary": None}]}


async def test_partial_run_injects_pins_and_skips_upstream(client: Client) -> None:
    definition = LINEAR_FLOW.model_copy(
        update={"pinned_data": {"template": _pin({"text": "From pin"})}}
    )
    ctx, store = _runtime(definition)
    run = await _start_draft_run(store, definition, "run-partial", "capture")
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-partial", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    assert [item.json_ for item in CaptureNode.received["capture"]] == [{"text": "From pin"}]
    # Nothing upstream of the start node executed.
    assert await store.get_json(step_output_key("ws-1", "run-partial", "emit")) is None


async def test_partial_run_runs_an_unpinned_trigger_on_its_boundary(client: Client) -> None:
    """Run from the step right after a trigger with no test data: the trigger
    is not refused for want of a pin — it runs, passing through its own
    output, and the start step reads it like any other run would."""
    ctx, store = _runtime(LINEAR_FLOW)
    run = await _start_draft_run(store, LINEAR_FLOW, "run-from-trigger", "template")
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-from-trigger", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    emitted = await store.get_json(step_output_key("ws-1", "run-from-trigger", "emit"))
    assert emitted == {"main": [{"json": {"value": "Ada"}, "binary": None}]}
    assert [item.json_ for item in CaptureNode.received["capture"]] == [{"text": "Hello Ada (Ada)"}]


async def test_partial_run_runs_unpinned_upstream_steps_first(client: Client) -> None:
    """Run from `capture` with nothing pinned: `template` has never produced
    data, so it runs first (and the trigger behind it) instead of the run being
    refused. "Run from here" means "test this step", not "pin everything
    before it first"."""
    ctx, store = _runtime(LINEAR_FLOW)
    run = await _start_draft_run(store, LINEAR_FLOW, "run-nopin", "capture")
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-nopin", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    assert [item.json_ for item in CaptureNode.received["capture"]] == [{"text": "Hello Ada (Ada)"}]


# -- Step Workbench 1.1-1.3: scope, mocks with ports, a past run's outputs -----


async def _start_scoped_run(
    store: InMemoryObjectStore, definition: FlowDefinition, run_id: str, options: dict[str, Any]
) -> RunInput:
    """Stage a draft run with a full `RunOptions` doc, as the studio writes it."""
    from tamtree_engine import draft_definition_key, run_options_key

    await store.put_json(
        draft_definition_key("ws-1", run_id),
        definition.model_dump(mode="json", by_alias=True),
    )
    await store.put_json(run_options_key("ws-1", run_id), options)
    return RunInput(run_id=run_id, flow_id="flow-1", flow_version=0, workspace_id="ws-1")


FORK_FALSE_FLOW = _flow(
    nodes=[
        {"id": "fork", "type": "test.fork", "params": {}},
        {"id": "capture", "type": "test.capture"},
    ],
    connections=[{"from_node": "fork", "from_port": "false", "to_node": "capture"}],
    order=["fork", "capture"],
)


async def test_a_mock_lands_on_the_port_it_names(client: Client) -> None:
    """Bug 2: a mocked If/Switch output used to land on `true` + `main` always,
    so a step on the `false` branch was skipped and the run still succeeded."""
    ctx, store = _runtime(FORK_FALSE_FLOW)
    run = await _start_scoped_run(
        store,
        FORK_FALSE_FLOW,
        "run-mock-port",
        {
            "start_node_id": "capture",
            "scope": "step",
            "mocks": {"fork": {"port": "false", "items": [{"json": {"branch": "no"}}]}},
        },
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-mock-port", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    assert [item.json_ for item in CaptureNode.received["capture"]] == [{"branch": "no"}]
    doc = await store.get_json(step_output_key("ws-1", "run-mock-port", "fork"))
    assert doc == {"false": [{"json": {"branch": "no"}}]}


async def test_scope_step_runs_one_step_and_nothing_downstream(client: Client) -> None:
    definition = LINEAR_FLOW.model_copy(update={"pinned_data": {"emit": _pin({"value": "Bo"})}})
    ctx, store = _runtime(definition)
    run = await _start_scoped_run(
        store, definition, "run-scope-step", {"start_node_id": "template", "scope": "step"}
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-scope-step", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    doc = await store.get_json(step_output_key("ws-1", "run-scope-step", "template"))
    assert doc == {"main": [{"json": {"text": "Hello Bo (Bo)"}, "binary": None}]}
    # Downstream of the step did not run.
    assert await store.get_json(step_output_key("ws-1", "run-scope-step", "capture")) is None


async def test_a_case_s_step_overrides_change_that_step_for_this_run_only(client: Client) -> None:
    """flow-test-management R2: a test case runs the flow under another
    configuration. The override replaces the step's param for this run; the
    flow's definition is untouched."""
    from tamtree_engine import draft_definition_key

    ctx, store = _runtime(LINEAR_FLOW)
    run = await _start_scoped_run(
        store,
        LINEAR_FLOW,
        "run-overrides",
        {
            "overrides": {
                "emit": {"value": "Grace"},
                "template": {"text": "Hi {{ $json['value'] }}"},
                "gone": {"text": "a step the flow no longer has is skipped"},
            }
        },
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-overrides", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    assert [item.json_ for item in CaptureNode.received["capture"]] == [{"text": "Hi Grace"}]
    staged = await store.get_json(draft_definition_key("ws-1", "run-overrides"))
    assert staged is not None
    assert staged["nodes"][0]["params"] == {"value": "Ada"}


async def test_source_run_outputs_keep_their_ports_and_vars_are_seeded(client: Client) -> None:
    """Bugs 2 and 3: replaying from a step after an If's `false` branch feeds it
    that branch, and `$vars` starts from the snapshot the server resolved."""
    flow = _vars_flow(
        nodes=[
            {"id": "fork", "type": "test.fork", "params": {}},
            {"id": "read", "type": "test.var_read", "params": {"text": '{{ $vars["flag"] }}'}},
        ],
        connections=[{"from_node": "fork", "from_port": "false", "to_node": "read"}],
        order=["fork", "read"],
        variables=[{"name": "flag", "type": "string", "default": "NO"}],
    )
    ctx, store = _runtime(flow)
    # What the original run recorded for `fork`: items on `false` only.
    await store.put_json(
        step_output_key("ws-1", "run-src", "fork"), {"false": [{"json": {"value": "x"}}]}
    )
    run = await _start_scoped_run(
        store,
        flow,
        "run-replay",
        {
            "start_node_id": "read",
            "scope": "from",
            "source_run_id": "run-src",
            "variables": {"flag": "SET-EARLIER"},
        },
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-replay", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    assert VarReadNode.resolved["read"] == "SET-EARLIER"
    assert await store.get_json(step_output_key("ws-1", "run-replay", "fork")) == {
        "false": [{"json": {"value": "x"}}]
    }


async def test_rerun_runs_a_recorded_step_again_and_stop_before_ends_cleanly(
    client: Client,
) -> None:
    """resume-plan R4: a step chosen to run again executes with today's
    settings instead of standing in with its recording; `stop_before` ends the
    run cleanly, as a success, without reaching the step."""
    flow = _flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "draft"}},
            {"id": "capture", "type": "test.capture"},
            {"id": "after", "type": "test.capture"},
        ],
        connections=[
            {"from_node": "emit", "to_node": "capture"},
            {"from_node": "capture", "to_node": "after"},
        ],
        order=["emit", "capture", "after"],
    )
    ctx, store = _runtime(flow)
    # The run being resumed recorded the old setting.
    await store.put_json(
        step_output_key("ws-1", "run-src", "emit"), {"main": [{"json": {"value": "final"}}]}
    )
    resume = {"start_node_id": "capture", "scope": "from", "source_run_id": "run-src"}
    async with create_worker(client, ctx, TQ_DEFAULT):
        CaptureNode.received.clear()
        run = await _start_scoped_run(store, flow, "run-reused", resume)
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-reused", task_queue=TQ_DEFAULT
        )
        assert result.status == "succeeded"
        assert [item.json_ for item in CaptureNode.received["capture"]] == [{"value": "final"}]

        CaptureNode.received.clear()
        run = await _start_scoped_run(
            store, flow, "run-rerun", {**resume, "rerun": ["emit"], "stop_before": ["after"]}
        )
        result = await client.execute_workflow(
            PipelineWorkflow.run, run, id="wf-run-rerun", task_queue=TQ_DEFAULT
        )
    assert result.status == "succeeded"
    assert [item.json_ for item in CaptureNode.received["capture"]] == [{"value": "draft"}]
    assert "after" not in CaptureNode.received


# -- §6.7 workflow variables (Phase 6) ----------------------------------------


def _vars_flow(
    nodes: list[dict[str, Any]],
    connections: list[dict[str, Any]],
    order: list[str],
    variables: list[dict[str, Any]],
) -> FlowDefinition:
    return _flow(nodes=nodes, connections=connections, order=order, variables=variables)


async def test_variables_seed_from_defaults_and_a_write_reaches_the_next_node(
    client: Client,
) -> None:
    flow = _vars_flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "go"}},
            {"id": "before", "type": "test.var_read", "params": {"text": '{{ $vars["flag"] }}'}},
            {
                "id": "write",
                "type": "test.var_write",
                "params": {"name": "flag", "value": "YES"},
            },
            {"id": "after", "type": "test.var_read", "params": {"text": '{{ $vars["flag"] }}'}},
        ],
        connections=[
            {"from_node": "emit", "to_node": "before"},
            {"from_node": "before", "to_node": "write"},
            {"from_node": "write", "to_node": "after"},
        ],
        order=["emit", "before", "write", "after"],
        variables=[{"name": "flag", "type": "string", "default": "NO"}],
    )
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-vars"),
            id="wf-run-vars",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "succeeded"
    # Seeded from the declaration, and the write is visible only downstream.
    assert VarReadNode.seen["before"] == {"flag": "NO"}
    assert VarReadNode.resolved["before"] == "NO"
    assert VarReadNode.seen["after"] == {"flag": "YES"}
    assert VarReadNode.resolved["after"] == "YES"


async def test_a_failed_step_writes_no_variables(client: Client) -> None:
    flow = _vars_flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "go"}},
            {
                "id": "write",
                "type": "test.var_write",
                "params": {"name": "flag", "value": "YES"},
                "settings": {"on_error": "continue"},
            },
            {"id": "after", "type": "test.var_read", "params": {"text": '{{ $vars["flag"] }}'}},
        ],
        connections=[
            {"from_node": "emit", "to_node": "write"},
            {"from_node": "write", "to_node": "after"},
        ],
        order=["emit", "write", "after"],
        variables=[{"name": "flag", "type": "string", "default": "NO"}],
    )
    VarWriteNode.fail_first = True  # no retries configured, so it just fails
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-vars-fail"),
            id="wf-run-vars-fail",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "succeeded"  # on_error=continue routes past it
    # The node buffered its write before raising; nothing was applied.
    assert VarReadNode.seen["after"] == {"flag": "NO"}


async def test_a_retried_step_writes_the_same_value_the_first_attempt_computed(
    client: Client,
) -> None:
    """D-V5: the snapshot rides the activity *input*, fixed at dispatch, so
    `{{ $vars["n"] + 1 }}` is 1 on every attempt — at-least-once execution
    cannot double-count."""
    flow = _vars_flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "go"}},
            {
                "id": "bump",
                "type": "test.var_write",
                "params": {"name": "n", "value": '{{ $vars["n"] + 1 }}'},
                "settings": {"retry_on_fail": True, "max_retries": 3},
            },
            {"id": "after", "type": "test.var_read", "params": {"text": '{{ $vars["n"] }}'}},
        ],
        connections=[
            {"from_node": "emit", "to_node": "bump"},
            {"from_node": "bump", "to_node": "after"},
        ],
        order=["emit", "bump", "after"],
        variables=[{"name": "n", "type": "number", "default": 0}],
    )
    VarWriteNode.fail_first = True
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-vars-retry"),
            id="wf-run-vars-retry",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "succeeded"
    assert VarWriteNode.attempts == 2  # it really did run twice
    assert VarReadNode.seen["after"] == {"n": 1}  # and counted once


async def test_a_pruned_branch_never_applies_its_write(client: Client) -> None:
    flow = _vars_flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "go"}},
            # Filter every item out, so everything downstream prunes.
            {"id": "gate", "type": "test.fail", "settings": {"on_error": "error_output"}},
            {
                "id": "write",
                "type": "test.var_write",
                "params": {"name": "flag", "value": "YES"},
            },
            {"id": "after", "type": "test.var_read", "params": {"text": '{{ $vars["flag"] }}'}},
        ],
        connections=[
            {"from_node": "emit", "to_node": "gate"},
            {"from_node": "gate", "from_port": "main", "to_node": "write"},
            {"from_node": "gate", "from_port": "error", "to_node": "after"},
        ],
        order=["emit", "gate", "write", "after"],
        variables=[{"name": "flag", "type": "string", "default": "NO"}],
    )
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-vars-pruned"),
            id="wf-run-vars-pruned",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "succeeded"
    assert VarWriteNode.attempts == 0  # the writer was pruned, not merely ignored
    assert VarReadNode.seen["after"] == {"flag": "NO"}


async def test_a_write_of_the_wrong_declared_type_fails_the_step(client: Client) -> None:
    flow = _vars_flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "go"}},
            {
                "id": "write",
                "type": "test.var_write",
                "params": {"name": "retries", "value": "not a number"},
            },
        ],
        connections=[{"from_node": "emit", "to_node": "write"}],
        order=["emit", "write"],
        variables=[{"name": "retries", "type": "number", "default": 0}],
    )
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        with pytest.raises(WorkflowFailureError) as exc:
            await client.execute_workflow(
                PipelineWorkflow.run,
                _run_input("run-vars-badtype"),
                id="wf-run-vars-badtype",
                task_queue=TQ_DEFAULT,
            )
    app_error = _find_application_error(exc.value)
    assert app_error is not None
    assert "declared as number" in str(app_error)


async def test_a_number_variable_takes_a_numeric_string(client: Client) -> None:
    """JSON is careless about which side of the string boundary a number sits
    on, so an API answering `"42"` must not fail the run."""
    flow = _vars_flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "go"}},
            {"id": "write", "type": "test.var_write", "params": {"name": "n", "value": "42"}},
            {"id": "after", "type": "test.var_read", "params": {"text": '{{ $vars["n"] }}'}},
        ],
        connections=[
            {"from_node": "emit", "to_node": "write"},
            {"from_node": "write", "to_node": "after"},
        ],
        order=["emit", "write", "after"],
        variables=[{"name": "n", "type": "number", "default": 0}],
    )
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-vars-coerce"),
            id="wf-run-vars-coerce",
            task_queue=TQ_DEFAULT,
        )
    assert VarReadNode.seen["after"] == {"n": 42}


async def test_a_flow_declaring_no_variables_dispatches_an_empty_scope(client: Client) -> None:
    """The whole feature is invisible to a flow that never asked for it."""
    flow = _flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "go"}},
            {"id": "read", "type": "test.var_read", "params": {"text": '{{ $vars["nope"] }}'}},
        ],
        connections=[{"from_node": "emit", "to_node": "read"}],
        order=["emit", "read"],
    )
    ctx, _ = _runtime(flow)
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input("run-vars-none"),
            id="wf-run-vars-none",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "succeeded"
    assert VarReadNode.seen["read"] == {}
    assert VarReadNode.resolved["read"] is None


async def test_a_crew_answer_keeps_its_citations_without_passage_text() -> None:
    """5.7: the turn's output keeps the passages its answer cited, so a chat
    read back later still has its sources. Not their text: this document is
    what `/v1/runs/{id}/output` serves."""
    ctx, store = _runtime(CREW_NODE_FLOW)
    activities = PipelineActivities(ctx)
    cited = [{"n": 1, "title": "Refund policy", "snippet": "Five days.", "text": "Whole passage."}]
    await activities._persist_run_answer(
        FinalizeRunInput(
            run=_run_input("run-cited"),
            status="succeeded",
            answer="Five days [1].",
            citations=cited,
        )
    )
    doc = await store.get_json(step_output_key("ws-1", "run-cited", "crew"))
    assert doc == {
        "main": [
            {
                "json": {
                    "answer": "Five days [1].",
                    "citations": [{"n": 1, "title": "Refund policy", "snippet": "Five days."}],
                }
            }
        ]
    }

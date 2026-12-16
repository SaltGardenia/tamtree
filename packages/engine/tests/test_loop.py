"""Loop — a pipeline step that runs another pipeline over and over.

Time-skipping workflow tests over the real child wiring. The graph stays
acyclic: iteration lives in `PipelineWorkflow._run_loop`, each pass is an
ordinary child pipeline under a `{node}:{k}.` prefix, and the two modes are
proved end to end — `for_each` batching with per-pass error isolation, and
do-while repetition whose condition is resolved in an activity against the
pass's output and the run's `$vars`.
"""

from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    FileObjectStore,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    ObjectStore,
    PipelineWorkflow,
    RunInput,
    RuntimeContext,
    StepRecord,
    UsageTotals,
    WorkspaceObjectStore,
    nested_trigger_input_key,
    step_output_key,
)
from tamtree_engine.lifecycle import RunLifecycleStatus, validate_transition
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_nodes.utility import LoopNode, ReturnNode, SubworkflowTriggerNode
from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .poll_store_stubs import PollStoreStubs

# -- doubles ----------------------------------------------------------------


class RecordingRunStore(PollStoreStubs):
    """RunStore double: records steps/transitions, trips `budget_exceeded` at
    `limit` (None = unlimited)."""

    def __init__(self, limit: Decimal | None = None) -> None:
        self.limit = limit
        self.status: RunLifecycleStatus = "queued"
        self.transitions: list[RunLifecycleStatus] = []
        self.steps: list[StepRecord] = []

    def _spent(self) -> Decimal:
        return sum(
            (
                record.cost_usd
                for record in self.steps
                # `cost_usd` is nullable. SQL `SUM` skips NULLs and so does
                # this — an unpriced step contributes nothing to a budget here
                # exactly as it does in Postgres, so the double keeps telling
                # the truth about the gate rather than a friendlier version.
                if record.status != "running" and record.cost_usd is not None
            ),
            Decimal(0),
        )

    async def transition_run(
        self,
        workspace_id: str,
        run_id: str,
        status: RunLifecycleStatus,
        *,
        error: dict[str, str] | None = None,
        output_ref: str | None = None,
    ) -> None:
        if validate_transition(self.status, status):
            self.status = status
            self.transitions.append(status)

    async def record_step(self, record: StepRecord) -> None:
        self.steps.append(record)

    async def budget_exceeded(self, workspace_id: str) -> bool:
        return self.limit is not None and self._spent() >= self.limit

    async def usage_totals(self, workspace_id: str, run_id: str) -> UsageTotals:
        return UsageTotals(total_cost_usd=self._spent(), tokens_in=0, tokens_out=0)

    async def clear_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str
    ) -> None:
        return None

    async def advance_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str, temporal: object
    ) -> str | None:
        # Nothing ever waits in this fake's queue: an advance clears the pointer.
        await self.clear_conversation(workspace_id, conversation_id, workflow_id=workflow_id)
        return None

    async def claim_queued_reply(
        self, workspace_id: str, conversation_id: str, *, run_id: str
    ) -> None:
        return None

    async def take_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> None:
        return None

    async def deliver_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> bool:
        return True

    async def create_triggered_run(
        self,
        workspace_id: str,
        flow_id: str,
        trigger_type: str,
        *,
        idempotency_key: str,
        trigger_id: str | None = None,
    ) -> None:
        return None

    async def create_error_run(
        self, workspace_id: str, flow_id: str, *, failed_run_id: str, idempotency_key: str
    ) -> None:
        return None


def _manifest(name: str) -> NodeManifest:
    return NodeManifest.model_validate(
        {
            "name": name,
            "display_name": name,
            "description": "test node",
            "category": "test",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [],
        }
    )


class SourceNode:
    """Parent-side source: emits `count` items, `{"n": 0..count-1}`."""

    count: ClassVar[int] = 5
    manifest: ClassVar[NodeManifest] = _manifest("test.source")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {
            "main": [
                Item.model_validate({"json": {"n": index}}) for index in range(SourceNode.count)
            ]
        }


class BumpNode:
    """Body-side worker: `n` doubled, and a `count` that climbs by one each
    pass — the loop-carried value a `while` condition watches."""

    manifest: ClassVar[NodeManifest] = _manifest("test.bump")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {
            "main": [
                Item.model_validate(
                    {
                        "json": {
                            "n": item.json_.get("n", 0) * 2,
                            "count": item.json_.get("count", 0) + 1,
                        }
                    }
                )
                for item in ctx.input_items()
            ]
        }


class ExplodeNode:
    """Body-side worker that fails on the batches named in `fail_on`."""

    fail_on: ClassVar[set[int]] = set()
    manifest: ClassVar[NodeManifest] = _manifest("test.explode")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items()
        if items and items[0].json_.get("n") in ExplodeNode.fail_on:
            raise RuntimeError(f"item {items[0].json_['n']} is poison")
        return {"main": items}


class SilentNode:
    """Body-side worker that emits nothing for the batches named in `silent_on`.

    A pass that legitimately produces no items is ordinary — a filter matched
    nothing, the record was already up to date — and it is precisely the case
    `main` cannot represent, because concatenating nothing leaves no trace.
    """

    silent_on: ClassVar[set[int]] = set()
    manifest: ClassVar[NodeManifest] = _manifest("test.silent")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items()
        if items and items[0].json_.get("n") in SilentNode.silent_on:
            return {"main": []}
        return {"main": items}


class ProbeNode:
    received: ClassVar[dict[str, list[Item]]] = {}
    manifest: ClassVar[NodeManifest] = _manifest("test.probe")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        ProbeNode.received[ctx.node_id] = ctx.input_items()
        return {"main": ctx.input_items()}


def _parent_flow(
    *,
    params: dict[str, Any] | None = None,
    on_error: str = "stop",
    variables: list[dict[str, Any]] | None = None,
    failed_probe: bool = False,
    status_probe: bool = False,
) -> FlowDefinition:
    nodes: list[dict[str, Any]] = [
        {"id": "src", "type": "test.source", "position": (0.0, 0.0)},
        {
            "id": "lp",
            "type": "tamtree.loop",
            "position": (1.0, 0.0),
            "params": {"flow_id": "flow-body"} | (params or {}),
            "settings": {"on_error": on_error},
        },
        {"id": "p", "type": "test.probe", "position": (2.0, 0.0)},
    ]
    connections: list[dict[str, Any]] = [
        {"from_node": "src", "from_port": "main", "to_node": "lp", "to_port": "main"},
        {"from_node": "lp", "from_port": "main", "to_node": "p", "to_port": "main"},
    ]
    order = ["src", "lp", "p"]
    if failed_probe:
        nodes.append({"id": "f", "type": "test.probe", "position": (2.0, 1.0)})
        connections.append(
            {"from_node": "lp", "from_port": "failed", "to_node": "f", "to_port": "main"}
        )
        order.append("f")
    if status_probe:
        nodes.append({"id": "s", "type": "test.probe", "position": (2.0, 2.0)})
        connections.append(
            {"from_node": "lp", "from_port": "status", "to_node": "s", "to_port": "main"}
        )
        order.append("s")
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": nodes,
            "connections": connections,
            "nodes_in_order": order,
            "variables": variables or [],
        }
    )


def _body_flow(*, worker: str = "test.bump", schema: Any = None) -> FlowDefinition:
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {
                    "id": "t",
                    "type": "tamtree.subworkflow_trigger",
                    "position": (0.0, 0.0),
                    "params": {"input_schema": schema} if schema is not None else {},
                },
                {"id": "w", "type": worker, "position": (1.0, 0.0)},
            ],
            "connections": [
                {"from_node": "t", "from_port": "main", "to_node": "w", "to_port": "main"}
            ],
            "nodes_in_order": ["t", "w"],
        }
    )


def _return_body_flow(
    *,
    status: str = "succeeded",
    message: str = "",
    source: str = "items",
    worker: str = "test.bump",
) -> FlowDefinition:
    """A body that ends in a Return step — trigger -> worker -> return."""
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "t", "type": "tamtree.subworkflow_trigger", "position": (0.0, 0.0)},
                {"id": "w", "type": worker, "position": (1.0, 0.0)},
                {
                    "id": "r",
                    "type": "tamtree.return",
                    "position": (2.0, 0.0),
                    "params": {"status": status, "message": message, "source": source},
                },
            ],
            "connections": [
                {"from_node": "t", "from_port": "main", "to_node": "w", "to_port": "main"},
                {"from_node": "w", "from_port": "main", "to_node": "r", "to_port": "main"},
            ],
            "nodes_in_order": ["t", "w", "r"],
        }
    )


def _nested_loop_flow(body_id: str) -> FlowDefinition:
    """A body that is itself a loop over `body_id` — used to walk the depth
    guard down until it refuses."""
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "t", "type": "tamtree.subworkflow_trigger", "position": (0.0, 0.0)},
                {
                    "id": "lp",
                    "type": "tamtree.loop",
                    "position": (1.0, 0.0),
                    "params": {"flow_id": body_id},
                    "settings": {"on_error": "continue"},
                },
            ],
            "connections": [
                {"from_node": "t", "from_port": "main", "to_node": "lp", "to_port": "main"}
            ],
            "nodes_in_order": ["t", "lp"],
        }
    )


def _registry() -> PluginRegistry:
    registry = PluginRegistry()
    impls = (
        SourceNode(),
        BumpNode(),
        ExplodeNode(),
        SilentNode(),
        ProbeNode(),
        LoopNode(),
        SubworkflowTriggerNode(),
        ReturnNode(),
    )
    for impl in impls:
        registry.register(GROUP_NODES, impl.manifest.name, impl, plugin="test-plugin")
    return registry


def _ctx(
    flows: dict[tuple[str, int], FlowDefinition],
    runs: RecordingRunStore,
    store: ObjectStore,
) -> RuntimeContext:
    return RuntimeContext(
        registry=_registry(),
        settings=EngineSettings(),
        object_store=store,
        flows=InMemoryFlowProvider(flows),
        runs=runs,
    )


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
def _reset() -> Iterator[None]:
    ProbeNode.received.clear()
    ExplodeNode.fail_on = set()
    SilentNode.silent_on = set()
    SourceNode.count = 5
    yield


async def _run(
    client: Client,
    flows: dict[tuple[str, int], FlowDefinition],
    *,
    run_id: str,
    runs: RecordingRunStore | None = None,
    store: ObjectStore | None = None,
    step_prefix: str = "",
) -> tuple[Any, RecordingRunStore, ObjectStore]:
    runs = runs or RecordingRunStore()
    store = store or InMemoryObjectStore()
    ctx = _ctx(flows, runs, store)
    run = RunInput(
        run_id=run_id,
        flow_id="flow-parent",
        flow_version=1,
        workspace_id="ws-1",
        step_prefix=step_prefix,
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        output = await client.execute_workflow(
            PipelineWorkflow.run, run, id=f"wf-{run_id}", task_queue=TQ_DEFAULT
        )
    return output, runs, store


def _passes(runs: RecordingRunStore, node_id: str = "lp") -> list[str]:
    """The pass prefixes a loop actually ran, in order — read off the step
    records its children left behind under `{node}:{k}.`."""
    return sorted(
        {
            record.node_id.split(".")[0]
            for record in runs.steps
            if record.node_id.startswith(f"{node_id}:")
        },
        key=lambda prefix: int(prefix.rsplit(":", 1)[1]),
    )


# -- for_each ---------------------------------------------------------------


async def test_for_each_runs_one_pass_per_item_and_concatenates(client: Client) -> None:
    output, runs, store = await _run(
        client,
        {("flow-parent", 1): _parent_flow(), ("flow-body", 1): _body_flow()},
        run_id="run-fe1",
    )
    assert output.status == "succeeded"
    # Five items, batch 1 -> five children, each under its own `lp:{k}.` prefix.
    assert _passes(runs) == [f"lp:{k}" for k in range(5)]
    # The loop's own output is every pass's items, in iteration order.
    assert [item.json_["n"] for item in ProbeNode.received["p"]] == [0, 2, 4, 6, 8]
    doc = await store.get_json(step_output_key("ws-1", "run-fe1", "lp"))
    assert doc is not None and doc["failed"] == []
    # One step record stands for the whole loop, not one per pass.
    assert [record.node_id for record in runs.steps].count("lp") == 1


async def test_for_each_batches_items(client: Client) -> None:
    output, runs, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(params={"batch_size": 2}),
            ("flow-body", 1): _body_flow(),
        },
        run_id="run-fe2",
    )
    assert output.status == "succeeded"
    # 5 items at 2 per pass -> 3 passes (2/2/1), and every item still came out.
    assert _passes(runs) == [f"lp:{k}" for k in range(3)]
    assert [item.json_["n"] for item in ProbeNode.received["p"]] == [0, 2, 4, 6, 8]


async def test_zero_input_items_runs_no_passes_and_prunes_downstream(client: Client) -> None:
    SourceNode.count = 0
    output, runs, _ = await _run(
        client,
        {("flow-parent", 1): _parent_flow(), ("flow-body", 1): _body_flow()},
        run_id="run-fe0",
    )
    assert output.status == "succeeded"
    assert not any(record.node_id.startswith("lp:") for record in runs.steps)
    assert "p" not in ProbeNode.received  # nothing on "main" -> the probe pruned


async def test_a_failed_pass_skips_to_the_failed_port(client: Client) -> None:
    ExplodeNode.fail_on = {2}
    output, _, store = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(params={"on_item_error": "skip"}, failed_probe=True),
            ("flow-body", 1): _body_flow(worker="test.explode"),
        },
        run_id="run-fes",
    )
    assert output.status == "succeeded"
    # The other four passes came through untouched, in order.
    assert [item.json_["n"] for item in ProbeNode.received["p"]] == [0, 1, 3, 4]
    # The bad batch landed on `failed`, naming its pass and carrying its items.
    (failed,) = ProbeNode.received["f"]
    assert failed.json_["iteration"] == 2
    assert failed.json_["items"] == [{"n": 2}]
    assert "poison" in failed.json_["error"]
    doc = await store.get_json(step_output_key("ws-1", "run-fes", "lp"))
    assert doc is not None and len(doc["failed"]) == 1


async def test_a_failed_pass_stops_the_run_by_default(client: Client) -> None:
    ExplodeNode.fail_on = {2}
    runs = RecordingRunStore()
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _run(
            client,
            {
                ("flow-parent", 1): _parent_flow(),
                ("flow-body", 1): _body_flow(worker="test.explode"),
            },
            run_id="run-fex",
            runs=runs,
        )
    assert "poison" in str(excinfo.value.cause)
    assert runs.transitions[-1] == "failed"
    assert "p" not in ProbeNode.received


async def test_for_each_refuses_a_list_it_cannot_finish_before_any_pass_runs(
    client: Client,
) -> None:
    """The data-loss edge: a list longer than the cap used to be cut short silently.

    Ten items at one per pass needs ten passes; three are allowed. Before, the
    loop ran three, dropped the other seven and reported **succeeded** — a green
    run over a third of the work. The count is known before pass 0 (the staging
    activity loads the list to slice it), so this is a refusal with nothing
    half-run, not a failure discovered a third of the way in.
    """
    SourceNode.count = 10
    runs = RecordingRunStore()
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _run(
            client,
            {
                ("flow-parent", 1): _parent_flow(params={"max_iterations": 3}),
                ("flow-body", 1): _body_flow(),
            },
            run_id="run-fecap",
            runs=runs,
        )
    message = str(excinfo.value.cause)
    assert "'lp'" in message
    assert "10 items" in message and "10 passes" in message and "only 3" in message
    # The whole point: it refused *before* doing a third of the work.
    assert not any(record.node_id.startswith("lp:") for record in runs.steps)


async def test_for_each_can_deliberately_process_just_the_first_passes(client: Client) -> None:
    """`continue` keeps the old truncating behaviour — now as an opt-in.

    Same ten-item list and three-pass cap as above. Saying so explicitly is a
    legitimate "just the first few" pattern; the defect was only ever that it
    was the unannounced default.
    """
    SourceNode.count = 10
    output, runs, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(
                params={"max_iterations": 3, "on_max_iterations": "continue"}
            ),
            ("flow-body", 1): _body_flow(),
        },
        run_id="run-fecont",
    )
    assert output.status == "succeeded"
    assert _passes(runs) == ["lp:0", "lp:1", "lp:2"]
    assert [item.json_["n"] for item in ProbeNode.received["p"]] == [0, 2, 4]


async def test_a_contract_violation_can_be_skipped_like_any_other_bad_item(
    client: Client,
) -> None:
    """A malformed item is bad data, and `skip` is what an author says about it.

    The batch never matches the body's `input_schema`, so no child starts — but
    under `skip` that now bounces to the `failed` port per pass instead of
    ending the run, which is what one bad row in a thousand deserves. The
    default (`stop`) still fails, pinned by
    `test_a_contract_violation_fails_without_starting_a_child` above.
    """
    schema = {
        "type": "object",
        "required": ["missing"],
        "properties": {"missing": {"type": "string"}},
    }
    runs = RecordingRunStore()
    output, _, store = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(params={"on_item_error": "skip"}, failed_probe=True),
            ("flow-body", 1): _body_flow(schema=schema),
        },
        run_id="run-lpvs",
        runs=runs,
    )
    assert output.status == "succeeded"
    # Every pass was refused, so nothing reached "main" and no child ever ran.
    assert "p" not in ProbeNode.received
    assert not any(record.node_id.startswith("lp:") for record in runs.steps)
    # All five land on `failed`, each naming its pass and its offending items.
    failed = ProbeNode.received["f"]
    assert [item.json_["iteration"] for item in failed] == [0, 1, 2, 3, 4]
    assert all("expected input" in item.json_["error"] for item in failed)
    doc = await store.get_json(step_output_key("ws-1", "run-lpvs", "lp"))
    assert doc is not None and len(doc["failed"]) == 5


async def test_a_stopped_loop_keeps_the_passes_that_already_succeeded(client: Client) -> None:
    """Item 3 of 5 fails under `stop`: the run fails, the first two survive.

    Returning straight out used to skip `finalize_loop_output` entirely, so the
    work that *had* completed left no output doc at all — "it failed" with no
    answer to "how far did it get?". The run still fails; the difference is that
    the operator can now see two passes finished and which one broke.
    """
    ExplodeNode.fail_on = {2}
    runs = RecordingRunStore()
    store = InMemoryObjectStore()
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _run(
            client,
            {
                ("flow-parent", 1): _parent_flow(),
                ("flow-body", 1): _body_flow(worker="test.explode"),
            },
            run_id="run-fepartial",
            runs=runs,
            store=store,
        )
    assert "poison" in str(excinfo.value.cause)
    assert runs.transitions[-1] == "failed"
    # Downstream still never runs — a failed step does not emit.
    assert "p" not in ProbeNode.received
    # But the two completed passes are on the loop's output doc.
    doc = await store.get_json(step_output_key("ws-1", "run-fepartial", "lp"))
    assert doc is not None
    assert [raw["json"]["n"] for raw in doc["main"]] == [0, 1]


async def test_a_failed_pass_routes_on_error_continue(client: Client) -> None:
    ExplodeNode.fail_on = {0}
    output, _, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(on_error="continue"),
            ("flow-body", 1): _body_flow(worker="test.explode"),
        },
        run_id="run-fec",
    )
    assert output.status == "succeeded"
    (item,) = ProbeNode.received["p"]
    assert item.json_["error"]["code"] == "LOOP_ERROR"


# -- the status port --------------------------------------------------------


async def test_the_status_port_emits_one_item_per_pass(client: Client) -> None:
    """The question `main` and `failed` cannot answer: what happened to item 37.

    Five items, five passes, five status items — each naming its iteration, the
    input it was handed and the output it produced. `main` carries the same work
    but flattened, with nothing tying an output back to the item that caused it.
    """
    output, _, store = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(status_probe=True),
            ("flow-body", 1): _body_flow(),
        },
        run_id="run-st1",
    )
    assert output.status == "succeeded"
    status = ProbeNode.received["s"]
    assert [item.json_["iteration"] for item in status] == [0, 1, 2, 3, 4]
    assert all(item.json_["status"] == "succeeded" for item in status)
    # Input and output sit side by side on the same item — the correlation.
    assert [item.json_["input"] for item in status] == [[{"n": k}] for k in range(5)]
    assert [item.json_["output"][0]["n"] for item in status] == [0, 2, 4, 6, 8]
    assert all(item.json_["items_out"] == 1 for item in status)
    assert all(item.json_["error"] is None for item in status)
    doc = await store.get_json(step_output_key("ws-1", "run-st1", "lp"))
    assert doc is not None and len(doc["status"]) == 5


async def test_the_status_port_records_the_failures_beside_the_successes(
    client: Client,
) -> None:
    """One stream carrying both outcomes, which is what makes a rollup possible.

    Pass 2 explodes under `skip`. `main` holds four items and `failed` one, and
    nothing joins them; `status` holds all five in order, so "48 ok, 2 failed"
    is one `Aggregate` away instead of a manual reconciliation of two ports.
    """
    ExplodeNode.fail_on = {2}
    output, _, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(
                params={"on_item_error": "skip"}, failed_probe=True, status_probe=True
            ),
            ("flow-body", 1): _body_flow(worker="test.explode"),
        },
        run_id="run-st2",
    )
    assert output.status == "succeeded"
    status = ProbeNode.received["s"]
    assert [item.json_["status"] for item in status] == [
        "succeeded",
        "succeeded",
        "failed",
        "succeeded",
        "succeeded",
    ]
    (bad,) = [item for item in status if item.json_["status"] == "failed"]
    assert bad.json_["iteration"] == 2
    assert "poison" in bad.json_["error"]
    # The failing pass still names the item that caused it — the whole point.
    assert bad.json_["input"] == [{"n": 2}]
    assert bad.json_["output"] == []


async def test_a_pass_that_emits_nothing_returns_nothing(client: Client) -> None:
    """The worst shape, found by writing a test that expected the opposite.

    A body whose worker legitimately emits nothing — a filter matched nothing,
    the record was already current — used to come back as the pass's own
    *input*: the output walk ran backwards through `nodes_in_order` looking for
    a non-empty `main` and reached the Sub-workflow Trigger, so five passes
    produced five items, two of them fabricated, and `main` gave no hint.

    A Return step cannot fix this on its own, which is the part worth knowing:
    an empty output prunes everything downstream of it, the Return included, so
    the body has no way to speak after the point it went quiet. The fix is that
    the trigger is not a candidate for the fallback at all.
    """
    SilentNode.silent_on = {1, 3}
    output, _, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(status_probe=True),
            ("flow-body", 1): _body_flow(worker="test.silent"),
        },
        run_id="run-st3",
    )
    assert output.status == "succeeded"
    # The two silent passes contribute nothing instead of echoing themselves.
    assert [item.json_["n"] for item in ProbeNode.received["p"]] == [0, 2, 4]
    # And `status` still accounts for all five, saying which produced nothing.
    status = ProbeNode.received["s"]
    assert [item.json_["iteration"] for item in status] == [0, 1, 2, 3, 4]
    assert [item.json_["items_out"] for item in status] == [1, 0, 1, 0, 1]
    assert all(item.json_["status"] == "succeeded" for item in status)


# -- Return -----------------------------------------------------------------


async def test_a_body_can_declare_its_own_outcome(client: Client) -> None:
    """ "Skipped — already indexed" is not something an engine can infer.

    A body that correctly did nothing and one that did the work both exit zero,
    so without the body saying so they are the same event. The declared status
    and note ride out on the caller's `status` port.
    """
    output, _, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(status_probe=True),
            ("flow-body", 1): _return_body_flow(status="skipped", message="already indexed"),
        },
        run_id="run-rt1",
    )
    assert output.status == "succeeded"
    status = ProbeNode.received["s"]
    assert [item.json_["status"] for item in status] == ["skipped"] * 5
    assert all(item.json_["message"] == "already indexed" for item in status)


async def test_a_return_after_a_silent_step_never_runs(client: Client) -> None:
    """The limit of the Return node, stated rather than discovered later.

    A step with no input items does not run, so a Return placed downstream of
    one that emitted nothing is pruned with everything else — the body cannot
    report "skipped" from a point it has already gone quiet. The pass is still
    correct (nothing in, nothing out, `status: succeeded`), but the *declared*
    outcome is unavailable, and an author who wants one must branch before the
    silence rather than after it.
    """
    SilentNode.silent_on = {1, 3}
    output, _, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(status_probe=True),
            ("flow-body", 1): _return_body_flow(
                source="none", status="skipped", message="nothing to do", worker="test.silent"
            ),
        },
        run_id="run-rt2",
    )
    assert output.status == "succeeded"
    status = ProbeNode.received["s"]
    # The passes that reached the Return declared themselves; the silent two
    # could not, and fall back to the engine's own reading.
    assert [item.json_["status"] for item in status] == [
        "skipped",
        "succeeded",
        "skipped",
        "succeeded",
        "skipped",
    ]
    # Crucially, neither silent pass echoes its input back.
    assert [item.json_["items_out"] for item in status] == [1, 0, 1, 0, 1]


async def test_a_returned_failure_fails_the_pass(client: Client) -> None:
    """A body's own verdict routes exactly as a crash does.

    `Return(status="failed")` under `skip` sends the pass to the `failed` port
    and carries on, which is what makes a business-level failure ("the invoice
    did not balance") as skippable as a technical one.
    """
    output, _, store = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(
                params={"on_item_error": "skip"}, failed_probe=True, status_probe=True
            ),
            ("flow-body", 1): _return_body_flow(status="failed", message="did not balance"),
        },
        run_id="run-rt3",
    )
    assert output.status == "succeeded"  # skip means the run survives
    assert [item.json_["status"] for item in ProbeNode.received["s"]] == ["failed"] * 5
    failed = ProbeNode.received["f"]
    assert [item.json_["iteration"] for item in failed] == [0, 1, 2, 3, 4]
    assert all("did not balance" in item.json_["error"] for item in failed)
    doc = await store.get_json(step_output_key("ws-1", "run-rt3", "lp"))
    assert doc is not None and doc["main"] == []


async def test_a_returned_failure_stops_the_run_by_default(client: Client) -> None:
    """The same verdict under the default `stop`: the run fails, naming the note."""
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _run(
            client,
            {
                ("flow-parent", 1): _parent_flow(),
                ("flow-body", 1): _return_body_flow(status="failed", message="did not balance"),
            },
            run_id="run-rt4",
        )
    assert "did not balance" in str(excinfo.value.cause)


async def test_return_wins_over_a_later_step_in_the_body(client: Client) -> None:
    """A body ending in a side effect returned the side effect's reply.

    Here the Return sits *before* a final probe step, so the old last-node rule
    would hand back the probe's output. The envelope wins wherever it sits,
    which is what makes the rule "what the body said" rather than "what sorted
    last".
    """
    body = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "t", "type": "tamtree.subworkflow_trigger", "position": (0.0, 0.0)},
                {
                    "id": "r",
                    "type": "tamtree.return",
                    "position": (1.0, 0.0),
                    "params": {"status": "succeeded", "source": "items"},
                },
                {"id": "tail", "type": "test.bump", "position": (2.0, 0.0)},
            ],
            "connections": [
                {"from_node": "t", "from_port": "main", "to_node": "r", "to_port": "main"},
                {"from_node": "r", "from_port": "main", "to_node": "tail", "to_port": "main"},
            ],
            "nodes_in_order": ["t", "r", "tail"],
        }
    )
    output, _, _ = await _run(
        client,
        {("flow-parent", 1): _parent_flow(status_probe=True), ("flow-body", 1): body},
        run_id="run-rt5",
    )
    assert output.status == "succeeded"
    # `test.bump` doubles `n`; the Return sits before it and still wins, so the
    # values are the untouched inputs rather than the tail's doubled ones.
    assert [item.json_["output"][0]["n"] for item in ProbeNode.received["s"]] == [0, 1, 2, 3, 4]


# -- while ------------------------------------------------------------------


async def test_while_repeats_until_the_condition_goes_false(client: Client) -> None:
    SourceNode.count = 1
    output, runs, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(
                params={"mode": "while", "condition": "{{ $json['count'] < 3 }}"}
            ),
            ("flow-body", 1): _body_flow(),
        },
        run_id="run-wh1",
    )
    assert output.status == "succeeded"
    # `count` climbs 1, 2, 3 — the third pass makes the condition false.
    assert _passes(runs) == [f"lp:{k}" for k in range(3)]
    # A while loop is a fold: only the last pass's output comes out.
    (item,) = ProbeNode.received["p"]
    assert item.json_ == {"n": 0, "count": 3}


async def test_while_is_do_while_so_the_body_always_runs_once(client: Client) -> None:
    SourceNode.count = 1
    output, runs, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(params={"mode": "while", "condition": "{{ False }}"}),
            ("flow-body", 1): _body_flow(),
        },
        run_id="run-wh0",
    )
    assert output.status == "succeeded"
    assert _passes(runs) == ["lp:0"]


async def test_while_condition_reads_the_runs_variables(client: Client) -> None:
    SourceNode.count = 1
    output, runs, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(
                params={"mode": "while", "condition": "{{ $json['count'] < $vars['rounds'] }}"},
                variables=[{"name": "rounds", "type": "number", "default": 2}],
            ),
            ("flow-body", 1): _body_flow(),
        },
        run_id="run-whv",
    )
    assert output.status == "succeeded"
    assert _passes(runs) == ["lp:0", "lp:1"]


async def test_hitting_the_cap_fails_by_default(client: Client) -> None:
    SourceNode.count = 1
    runs = RecordingRunStore()
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _run(
            client,
            {
                ("flow-parent", 1): _parent_flow(
                    params={
                        "mode": "while",
                        "condition": "{{ True }}",
                        "max_iterations": 2,
                    }
                ),
                ("flow-body", 1): _body_flow(),
            },
            run_id="run-whc",
            runs=runs,
        )
    assert "'lp'" in str(excinfo.value.cause)
    assert "without its condition becoming false" in str(excinfo.value.cause)
    assert runs.transitions[-1] == "failed"


async def test_hitting_the_cap_can_carry_on_with_the_last_output(client: Client) -> None:
    SourceNode.count = 1
    output, _, _ = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(
                params={
                    "mode": "while",
                    "condition": "{{ True }}",
                    "max_iterations": 2,
                    "on_max_iterations": "continue",
                }
            ),
            ("flow-body", 1): _body_flow(),
        },
        run_id="run-whk",
    )
    assert output.status == "succeeded"
    (item,) = ProbeNode.received["p"]
    assert item.json_["count"] == 2  # the second pass's output, emitted as-is


async def test_an_unreadable_condition_fails_the_run(client: Client) -> None:
    SourceNode.count = 1
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _run(
            client,
            {
                ("flow-parent", 1): _parent_flow(
                    # The dotted form the evaluator has never supported.
                    params={"mode": "while", "condition": "{{ $json.count < 3 }}"}
                ),
                ("flow-body", 1): _body_flow(),
            },
            run_id="run-whe",
        )
    assert "could not be read" in str(excinfo.value.cause)


# -- guards -----------------------------------------------------------------


async def test_a_contract_violation_fails_without_starting_a_child(client: Client) -> None:
    schema = {
        "type": "object",
        "required": ["missing"],
        "properties": {"missing": {"type": "string"}},
    }
    runs = RecordingRunStore()
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _run(
            client,
            {
                ("flow-parent", 1): _parent_flow(),
                ("flow-body", 1): _body_flow(schema=schema),
            },
            run_id="run-lpv",
            runs=runs,
        )
    assert "expected input" in str(excinfo.value.cause)
    assert not any(record.node_id.startswith("lp:") for record in runs.steps)


async def test_a_loop_runs_against_the_real_file_backed_store(
    client: Client, tmp_path: Path
) -> None:
    """Every other test here runs on `InMemoryObjectStore`, which validates no
    keys at all — so the `{node}:{k}` pass id sailed through the suite while
    breaking *every* Loop node in a real deployment: `FileObjectStore`,
    `S3ObjectStore` and the `WorkspaceObjectStore` tenant fence all enforce a
    per-segment charset that omitted `:`, and the first pass died staging its
    trigger doc. Run one loop through the real backend *behind the fence* so
    that can't ship again."""
    store = WorkspaceObjectStore(FileObjectStore(tmp_path / "objects"), "ws-1")
    output, runs, _ = await _run(
        client,
        {("flow-parent", 1): _parent_flow(), ("flow-body", 1): _body_flow()},
        run_id="run-fs1",
        store=store,
    )
    assert output.status == "succeeded"
    assert _passes(runs) == [f"lp:{k}" for k in range(5)]
    assert [item.json_["n"] for item in ProbeNode.received["p"]] == [0, 2, 4, 6, 8]
    # The colon-bearing keys really are on disk, readable back through the fence.
    assert await store.get_json(step_output_key("ws-1", "run-fs1", "lp:0")) is not None
    assert await store.get_json(nested_trigger_input_key("ws-1", "run-fs1", "lp:0.")) is not None


async def test_a_loop_charges_one_nesting_level_however_many_passes(client: Client) -> None:
    """The `:{k}` marker is a colon, so the depth guard — which counts
    dots — sees one level per loop, not one per pass. Three loops deep is the
    limit; the fourth refuses."""
    output, _, store = await _run(
        client,
        {
            ("flow-parent", 1): _parent_flow(on_error="continue"),
            ("flow-body", 1): _nested_loop_flow("flow-body-2"),
            ("flow-body-2", 1): _nested_loop_flow("flow-body-3"),
            ("flow-body-3", 1): _body_flow(),
        },
        run_id="run-lpd",
    )
    assert output.status == "succeeded"
    # Two loops nested inside the outer one still ran: prefixes stayed at one
    # dot per level, and the innermost body did its work.
    assert await store.get_json(step_output_key("ws-1", "run-lpd", "lp:0.lp:0.lp:0.w")) is not None


async def test_the_depth_guard_refuses_a_loop_too_deep(client: Client) -> None:
    output, _, store = await _run(
        client,
        {("flow-parent", 1): _parent_flow(on_error="continue"), ("flow-body", 1): _body_flow()},
        run_id="run-lpx",
        step_prefix="a.b.c.",
    )
    assert output.status == "succeeded"  # nested + continue: the parent decides
    doc = await store.get_json(step_output_key("ws-1", "run-lpx", "a.b.c.lp"))
    assert doc is not None
    (raw,) = doc["main"]
    assert "max nesting depth" in raw["json"]["error"]["message"]


def test_the_return_key_matches_between_the_engine_and_the_node() -> None:
    """Two spellings of one envelope key, in packages that may not import each
    other (lint-imports rule 7). The node stamps it, the engine reads it back;
    if they drift, every Return silently stops being honoured and the caller
    quietly falls back to guessing. Nothing else would fail."""
    from tamtree_engine.activities.pipeline.base import RETURN_KEY as engine_key
    from tamtree_nodes.utility import RETURN_KEY as node_key

    assert engine_key == node_key

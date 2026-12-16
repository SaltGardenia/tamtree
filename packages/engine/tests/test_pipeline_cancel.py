"""A cancel that lands while a pipeline step's activity is running.

Temporal delivers it to the workflow as that activity's
`ActivityError(cause=CancelledError)`, not as a bare cancel. The step path
treated it as the step failing: `on_error: stop` finalized the run `failed`,
and `continue`/`error_output` wrote an error item and ran the rest of the flow
after the cancel. It is a cancel, whatever the node's on_error says.

The same holds one level down: a cancel that lands while a Loop pass or an
Execute Sub-workflow child is running reaches the parent as the child's
`ChildWorkflowError(cause=CancelledError)`. That was folded into a `failed`
RunOutput too, so a loop skipping failed items went on to its next pass.
"""

import asyncio
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryObjectStore,
    PipelineWorkflow,
    RunInput,
    RuntimeContext,
)
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_nodes.utility import SubworkflowNode
from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client, WorkflowFailureError, WorkflowHandle
from temporalio.exceptions import CancelledError

from . import test_loop
from .test_approval import RecordingRunStore
from .test_pipeline import (
    CaptureNode,
    EmitNode,
    StaticFlowProvider,
    _flow,
    _run_input,
    client,
    env,
)

__all__ = ["client", "env"]  # the module-scoped Temporal fixtures, reused


class BlockingNode:
    """Runs until the test lets it go, so a cancel can land mid-step."""

    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "test.block",
            "display_name": "Block",
            "description": "waits for the test",
            "category": "test",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}, {"name": "error"}],
            "params": [],
        }
    )
    entered: ClassVar[asyncio.Event]
    release: ClassVar[asyncio.Event]
    calls: ClassVar[int] = 0

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        BlockingNode.calls += 1
        BlockingNode.entered.set()
        await BlockingNode.release.wait()
        return {"main": ctx.input_items()}


@pytest.mark.parametrize("on_error", ["stop", "continue", "error_output"])
async def test_a_cancel_during_a_step_ends_cancelled_not_failed(
    client: Client, on_error: str
) -> None:
    BlockingNode.entered, BlockingNode.release = asyncio.Event(), asyncio.Event()
    CaptureNode.received = {}
    registry = PluginRegistry()
    for impl in (EmitNode(), BlockingNode(), CaptureNode()):
        registry.register(GROUP_NODES, impl.manifest.name, impl, plugin="test-plugin")
    provider = StaticFlowProvider()
    provider.flows[("flow-1", 1)] = _flow(
        nodes=[
            {"id": "emit", "type": "test.emit", "params": {"value": "x"}},
            {"id": "block", "type": "test.block", "settings": {"on_error": on_error}},
            {"id": "after_main", "type": "test.capture"},
            {"id": "after_error", "type": "test.capture"},
        ],
        connections=[
            {"from_node": "emit", "to_node": "block"},
            {"from_node": "block", "from_port": "main", "to_node": "after_main"},
            {"from_node": "block", "from_port": "error", "to_node": "after_error"},
        ],
        order=["emit", "block", "after_main", "after_error"],
    )
    runs = RecordingRunStore()
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=provider,
        runs=runs,
    )
    run_id = f"run-cancel-step-{on_error}"
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle: WorkflowHandle[Any, Any] = await client.start_workflow(
            PipelineWorkflow.run, _run_input(run_id), id=f"wf-{run_id}", task_queue=TQ_DEFAULT
        )
        await asyncio.wait_for(BlockingNode.entered.wait(), timeout=10)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError) as excinfo:
            await handle.result()
        BlockingNode.release.set()
    assert isinstance(excinfo.value.cause, CancelledError)
    assert runs.transitions[-1] == "cancelled"
    assert "failed" not in runs.transitions
    assert CaptureNode.received == {}  # nothing ran after the cancel


def _parent(node_type: str, params: dict[str, Any]) -> FlowDefinition:
    """source -> a Loop or Execute Sub-workflow over `flow-body` -> probe, with
    `on_error: continue`, the setting that let a cancelled child carry on."""
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "src", "type": "test.source", "position": (0.0, 0.0)},
                {
                    "id": "lp",
                    "type": node_type,
                    "position": (1.0, 0.0),
                    "params": {"flow_id": "flow-body"} | params,
                    "settings": {"on_error": "continue"},
                },
                {"id": "p", "type": "test.probe", "position": (2.0, 0.0)},
            ],
            "connections": [
                {"from_node": "src", "from_port": "main", "to_node": "lp", "to_port": "main"},
                {"from_node": "lp", "from_port": "main", "to_node": "p", "to_port": "main"},
            ],
            "nodes_in_order": ["src", "lp", "p"],
        }
    )


@pytest.mark.parametrize(
    ("node_type", "params"),
    [
        ("tamtree.loop", {"on_item_error": "skip"}),
        ("tamtree.subworkflow", {}),
    ],
    ids=["loop-skip", "subworkflow"],
)
async def test_a_cancel_during_a_child_flow_ends_cancelled_not_failed(
    client: Client, node_type: str, params: dict[str, Any]
) -> None:
    BlockingNode.entered, BlockingNode.release = asyncio.Event(), asyncio.Event()
    BlockingNode.calls = 0
    test_loop.ProbeNode.received.clear()
    test_loop.SourceNode.count = 3
    runs = test_loop.RecordingRunStore()
    ctx = test_loop._ctx(
        {
            ("flow-parent", 1): _parent(node_type, params),
            ("flow-body", 1): test_loop._body_flow(worker="test.block"),
        },
        runs,
        InMemoryObjectStore(),
    )
    for impl in (BlockingNode(), SubworkflowNode()):
        ctx.registry.register(GROUP_NODES, impl.manifest.name, impl, plugin="test-plugin")
    run_id = f"run-cancel-child-{node_type}"
    run = RunInput(run_id=run_id, flow_id="flow-parent", flow_version=1, workspace_id="ws-1")
    try:
        async with create_worker(client, ctx, TQ_DEFAULT):
            handle: WorkflowHandle[Any, Any] = await client.start_workflow(
                PipelineWorkflow.run, run, id=f"wf-{run_id}", task_queue=TQ_DEFAULT
            )
            await asyncio.wait_for(BlockingNode.entered.wait(), timeout=10)
            await handle.cancel()
            with pytest.raises(WorkflowFailureError) as excinfo:
                await asyncio.wait_for(handle.result(), timeout=30)
            BlockingNode.release.set()
    finally:
        test_loop.SourceNode.count = 5
    assert isinstance(excinfo.value.cause, CancelledError)
    assert runs.transitions[-1] == "cancelled"
    assert "failed" not in runs.transitions
    assert BlockingNode.calls == 1  # no second pass started after the cancel
    assert test_loop.ProbeNode.received == {}  # and nothing downstream ran

"""A cancel that lands while a pipeline step's activity is running.

Temporal delivers it to the workflow as that activity's
`ActivityError(cause=CancelledError)`, not as a bare cancel. The step path
treated it as the step failing: `on_error: stop` finalized the run `failed`,
and `continue`/`error_output` wrote an error item and ran the rest of the flow
after the cancel. It is a cancel, whatever the node's on_error says.
"""

import asyncio
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryObjectStore,
    PipelineWorkflow,
    RuntimeContext,
)
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client, WorkflowFailureError, WorkflowHandle
from temporalio.exceptions import CancelledError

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

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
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

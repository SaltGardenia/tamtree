"""A node step heartbeats for as long as it runs — the 30 s heartbeat timeout is
worker-crash detection, not a ceiling on node duration.

Before this, `_execute_step` heartbeated only on entry and on return, so the 30 s
`heartbeat_timeout` (`workflows/pipeline.py`) silently killed any step slower than that
whatever the author's `timeout_s` said — reproduced against a real Temporal with
a 40 s node and `timeout_s: 120`. `_heartbeating` wraps the node's execution in a
background heartbeater, so a slow step survives up to `timeout_s` while a crashed
worker is still detected in 30 s.

The prod repro itself is not a test here: it needs `start_local` (no time
skipping) and 40 s of wall clock. These cover the mechanism and its wiring.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import pytest
import temporalio.activity
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryObjectStore,
    PipelineWorkflow,
    RunInput,
    RuntimeContext,
)
from tamtree_engine.activities.pipeline import step as pipeline_activities
from tamtree_engine.stores import InMemoryFlowProvider
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

# -- the mechanism --------------------------------------------------------------


@pytest.fixture
def beats(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count `activity.heartbeat()` calls without an activity context."""
    counted: list[int] = []
    monkeypatch.setattr(temporalio.activity, "heartbeat", lambda *a: counted.append(1))
    return counted


async def test_heartbeats_repeatedly_while_the_block_runs(beats: list[int]) -> None:
    async with pipeline_activities._heartbeating(0.01):
        await asyncio.sleep(0.2)
    assert len(beats) >= 3, f"expected the background heartbeater to fire, got {len(beats)}"


async def test_heartbeater_stops_with_the_block(beats: list[int]) -> None:
    async with pipeline_activities._heartbeating(0.01):
        await asyncio.sleep(0.1)
    settled = len(beats)
    await asyncio.sleep(0.1)
    assert len(beats) == settled, "the heartbeater outlived its block"


async def test_body_exception_propagates_and_heartbeater_is_cleaned_up(beats: list[int]) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        async with pipeline_activities._heartbeating(0.01):
            await asyncio.sleep(0.05)
            raise RuntimeError("boom")
    settled = len(beats)
    await asyncio.sleep(0.1)
    assert len(beats) == settled


async def test_fast_block_costs_no_heartbeat(beats: list[int]) -> None:
    async with pipeline_activities._heartbeating(30.0):
        pass
    assert beats == []


# -- the wiring: a real step run heartbeats mid-execution -----------------------


def _manifest(**overrides: Any) -> NodeManifest:
    base: dict[str, Any] = {
        "display_name": "Slow",
        "description": "sleeps, so the step outlives one heartbeat interval",
        "category": "test",
        "kind": "trigger",
        "inputs": [],
        "outputs": [{"name": "main"}],
        "params": [],
    }
    return NodeManifest.model_validate(base | overrides)


class SlowNode:
    manifest: ClassVar[NodeManifest] = _manifest(name="test.slow")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        await asyncio.sleep(0.2)
        return {"main": [Item.model_validate({"json": {"ok": True}})]}


SLOW_FLOW = FlowDefinition.model_validate(
    {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "slow",
                "type": "test.slow",
                "position": (0.0, 0.0),
                "settings": {"timeout_s": 120},
            }
        ],
        "connections": [],
        "nodes_in_order": ["slow"],
    }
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


async def test_execute_step_heartbeats_while_the_node_runs(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted: list[int] = []
    original = temporalio.activity.heartbeat

    def counting(*details: Any) -> None:
        counted.append(1)
        original(*details)

    monkeypatch.setattr(temporalio.activity, "heartbeat", counting)
    monkeypatch.setattr(pipeline_activities, "_STEP_HEARTBEAT_S", 0.02)

    registry = PluginRegistry()
    registry.register(GROUP_NODES, "test.slow", SlowNode(), plugin="test-plugin")
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({("flow-hb", 1): SLOW_FLOW}),
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            PipelineWorkflow.run,
            RunInput(run_id="run-hb", flow_id="flow-hb", flow_version=1, workspace_id="ws-1"),
            id="wf-run-hb",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "succeeded"
    # entry + return account for 2; anything beyond came from the background
    # heartbeater running during the node's 0.2 s.
    assert len(counted) > 2, f"no mid-execution heartbeats: {len(counted)} total"

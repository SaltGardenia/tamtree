"""Run one `FlowDefinition` end-to-end on an ephemeral in-process worker —
the `tamtree run <flow.json>` CLI path and the golden-corpus harness.
Uses a private task queue and in-memory stores; the Temporal server (dev
Compose or a test environment) provides the durability."""

from dataclasses import dataclass, field
from typing import Any

from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.ids import uuid7
from temporalio.client import Client

from tamtree_engine.assets import InMemoryAssetStore
from tamtree_engine.models import RunInput, RunOutput
from tamtree_engine.runtime import EngineSettings, RuntimeContext
from tamtree_engine.stores import (
    Indexer,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    Retriever,
    WorkspaceObjectStore,
    step_output_key,
    trigger_input_key,
)
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.pipeline import PipelineWorkflow

__all__ = ["LocalRunResult", "run_flow_locally"]

LOCAL_FLOW_ID = "local-flow"
LOCAL_WORKSPACE_ID = "ws-local"


@dataclass
class LocalRunResult:
    output: RunOutput
    # node id -> {port: [item dicts]} for every node that produced output
    node_outputs: dict[str, dict[str, list[dict[str, Any]]]] = field(default_factory=dict)


async def run_flow_locally(
    client: Client,
    definition: FlowDefinition,
    *,
    registry: PluginRegistry | None = None,
    run_id: str | None = None,
    trigger_input: dict[str, Any] | None = None,
    retriever: Retriever | None = None,
    indexer: Indexer | None = None,
) -> LocalRunResult:
    """Execute `definition` once and collect every node's output doc.

    `retriever` binds `ctx.knowledge()` for a flow containing a
    `knowledge_search` node. Unlike `ctx.assets`, this gets no in-memory
    fallback: a save-then-load chain is self-contained within one run, but there
    is nothing to *retrieve* locally unless a corpus was indexed first, so a
    default fake would answer every question with silence. Left unset, the node
    raises — which is the honest outcome, and the caller (a test, or a CLI run
    against a seeded fake) supplies one when it means to search.

    `indexer` binds `ctx.indexing()` for a flow containing a `knowledge_upsert`
    node, on exactly the same terms and for a sharper version of the same
    reason: a default fake would accept every document and store it nowhere.

    `trigger_input` is the payload the flow's trigger node receives, staged the
    way every other ingress stages one (one item on `main`). Without it
    a flow whose Manual Trigger expects data can only be run from the editor,
    which is what made `tamtree run` unscriptable for exactly the flows most
    worth scripting.
    """
    if registry is None:
        registry = PluginRegistry()
        registry.discover()
    run_id = run_id or str(uuid7())
    store = InMemoryObjectStore()
    # DB-less runner: back `ctx.assets` with an in-memory store over the same
    # object store, so a flow using Save/Load/List Asset runs end-to-end
    # (bytes a `Save Asset` writes are read back through a `Load Asset` ref).
    asset_store = InMemoryAssetStore(
        object_store=WorkspaceObjectStore(store, LOCAL_WORKSPACE_ID),
        workspace_id=LOCAL_WORKSPACE_ID,
        run_id=run_id,
    )
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=store,
        flows=InMemoryFlowProvider({(LOCAL_FLOW_ID, 1): definition}),
        asset_store=asset_store,
        retriever=retriever,
        indexer=indexer,
    )
    if trigger_input is not None:
        await store.put_json(
            trigger_input_key(LOCAL_WORKSPACE_ID, run_id), {"main": [{"json": trigger_input}]}
        )
    task_queue = f"tq-local-{run_id}"
    async with create_worker(client, ctx, task_queue):
        output = await client.execute_workflow(
            PipelineWorkflow.run,
            RunInput(
                run_id=run_id,
                flow_id=LOCAL_FLOW_ID,
                flow_version=1,
                workspace_id=LOCAL_WORKSPACE_ID,
            ),
            id=f"local-{run_id}",
            task_queue=task_queue,
        )
    result = LocalRunResult(output=output)
    for node in definition.nodes:
        doc = await store.get_json(step_output_key(LOCAL_WORKSPACE_ID, run_id, node.id))
        if doc is not None:
            result.node_outputs[node.id] = doc
    return result

"""Phase 3 end to end: `examples/flows/rag-check.flow.json` through the real engine.

The golden corpus runner cannot execute this flow — it is deliberately DB-less,
and `Search Knowledge` needs `RuntimeContext.retriever` while `Chat` needs a
model profile. So the example is an authoring fixture there (parsed and
schema-validated), and its *execution* lives here, where a retriever and a
stand-in for the answering step can be supplied.

What this pins is the whole path the phase exists to open: a pipeline retrieves
from a knowledge base, an answer is produced from those passages, a detector
screens it, and the two verdicts route to different branches — with the pruned
branch actually pruned. None of it was reachable from a pipeline before.
"""

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, ClassVar, Literal

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    PipelineWorkflow,
    RunInput,
    RuntimeContext,
    step_output_key,
)
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_nodes.knowledge.retrieve_check import CheckNode, RetrieveNode
from tamtree_nodes.utility import ManualTriggerNode, SetNode
from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest
from tamtree_plugin_sdk.extensions import DetectorVerdict, GuardrailContext
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_plugin_sdk.retrieval import RetrievalPayload, RetrievalUsed, RetrievedChunk
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

GROUP_GUARDRAILS = "tamtree.guardrails"
EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "flows" / "rag-check.flow.json"

PASSAGES = [
    RetrievedChunk(
        id="c1",
        document_id="refunds-policy",
        document_title="Refunds policy",
        ord=0,
        text="Refunds are processed within five working days.",
        score=0.92,
        metadata={"lang": "en"},
    ),
    RetrievedChunk(
        id="c2",
        document_id="refunds-policy",
        document_title="Refunds policy",
        ord=1,
        text="A receipt is required for any refund over 50.",
        score=0.71,
        metadata={"lang": "en"},
    ),
]


class FixedRetriever:
    """Stands in for `EngineRetriever`. What it returns does not matter here —
    the same-ranking guarantee is pinned in the server suite; what matters is
    that a node reached a knowledge base at all."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        *,
        kb_ids: list[str] | None = None,
        k: int | None = None,
        mode: str | None = None,
        alpha: float | None = None,
        filters: dict[str, Any] | None = None,
        threshold: float | None = None,
        neighbor_radius: int | None = None,
        rerank: bool | None = None,
        explain: bool = False,
        max_rounds: int | None = None,
    ) -> RetrievalPayload:
        self.calls.append({"workspace_id": workspace_id, "kb_id": kb_id, "query": query, "k": k})
        chunks = list(PASSAGES)
        return RetrievalPayload(
            chunks=chunks,
            chunk_ids=[chunk.id for chunk in chunks],
            used=RetrievalUsed(
                mode=mode or "hybrid",
                k=k or len(chunks),
                alpha=alpha,
                distance_metric="cosine",
                embed_profile="fake",
                vector_store="fake",
                neighbor_radius=neighbor_radius or 0,
            ),
        )


class StubChatNode:
    """Registered as `tamtree.llm_chat` for this test only: the real Chat node
    lives in `packages/ai` and would want a provider. It emits the same
    `{text, ...}` shape, which is all the Check node downstream reads — and it
    echoes the passages it was given, so a broken Retrieve shows up here."""

    answer: ClassVar[str] = "Refunds take five working days."

    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "tamtree.llm_chat",
            "display_name": "Chat",
            "description": "Test stand-in for the model call.",
            "category": "AI",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [
                {
                    "name": "system_prompt",
                    "label": "System prompt",
                    "type": "string",
                    "default": "",
                },
                {"name": "prompt", "label": "Prompt", "type": "string", "required": True},
            ],
        }
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        out: list[Item] = []
        for item in ctx.input_items():
            out.append(
                Item.model_validate(
                    {
                        "json": {
                            "text": self.answer,
                            "asked": str(ctx.param("prompt", item) or ""),
                            # The passages the answer was grounded in travel on,
                            # which is what makes the groundedness judge able to
                            # grade this step later.
                            "chunk_ids": list(item.json_.get("chunk_ids") or []),
                        }
                    }
                )
            )
        return {"main": out}


class ScriptedDetector:
    """A `pii` detector whose verdict the test chooses."""

    name: ClassVar[str] = "pii"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"in", "out"})
    verdict: ClassVar[DetectorVerdict] = DetectorVerdict(action="allow")
    seen: ClassVar[list[str]] = []

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        ScriptedDetector.seen.append(text)
        return ScriptedDetector.verdict


def _registry() -> PluginRegistry:
    registry = PluginRegistry()
    for node in (
        ManualTriggerNode(),
        SetNode(),
        RetrieveNode(),
        CheckNode(),
        StubChatNode(),
    ):
        registry.register(GROUP_NODES, node.manifest.name, node, plugin="test-plugin")
    registry.register(GROUP_GUARDRAILS, "pii", ScriptedDetector(), plugin="test-plugin")
    return registry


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
    ScriptedDetector.verdict = DetectorVerdict(action="allow")
    ScriptedDetector.seen.clear()
    yield


def _definition() -> FlowDefinition:
    return FlowDefinition.model_validate_json(EXAMPLE.read_text())


async def _run(client: Client, run_id: str) -> tuple[Any, dict[str, Any], FixedRetriever]:
    definition = _definition()
    store = InMemoryObjectStore()
    retriever = FixedRetriever()
    ctx = RuntimeContext(
        registry=_registry(),
        settings=EngineSettings(),
        object_store=store,
        flows=InMemoryFlowProvider({("flow-rag", 1): definition}),
        retriever=retriever,
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        output = await client.execute_workflow(
            PipelineWorkflow.run,
            RunInput(run_id=run_id, flow_id="flow-rag", flow_version=1, workspace_id="ws-1"),
            id=f"run-{run_id}",
            task_queue=TQ_DEFAULT,
        )
    docs: dict[str, Any] = {}
    for node in definition.nodes:
        doc = await store.get_json(step_output_key("ws-1", run_id, node.id))
        if doc is not None:
            docs[node.id] = doc
    return output, docs, retriever


def test_the_example_parses_against_the_canonical_schema() -> None:
    """The corpus runner skips executing this one, so nothing else would catch
    a typo in it."""
    definition = _definition()
    assert definition.flow_type == "pipeline"
    assert [node.type for node in definition.nodes] == [
        "tamtree.manual_trigger",
        "tamtree.set",
        "tamtree.retrieve",
        "tamtree.llm_chat",
        "tamtree.check",
        "tamtree.set",
        "tamtree.set",
    ]
    # Both of Check's ports are wired, or the example would not demonstrate the
    # thing it exists to demonstrate.
    ports = {
        (conn.from_node, conn.from_port, conn.to_node)
        for conn in definition.connections
        if conn.from_node == "screen"
    }
    assert ports == {("screen", "main", "reply"), ("screen", "failed", "review")}


async def test_a_clean_answer_flows_to_the_reply_branch(client: Client) -> None:
    """The whole path, end to end and through the real engine: retrieve from a
    knowledge base, answer from the passages, screen the answer, send it."""
    ScriptedDetector.verdict = DetectorVerdict(action="allow")

    output, docs, retriever = await _run(client, "rag-clean")

    assert output.status == "succeeded"
    # The search happened, bound to the run's workspace and carrying the
    # question the trigger produced — so the expression resolved per item.
    assert len(retriever.calls) == 1
    assert retriever.calls[0]["workspace_id"] == "ws-1"
    assert "refund" in retriever.calls[0]["query"].lower()
    assert retriever.calls[0]["k"] == 4

    passages = docs["passages"]["main"][0]["json"]
    assert [chunk["id"] for chunk in passages["chunks"]] == ["c1", "c2"]
    assert passages["chunk_ids"] == ["c1", "c2"]
    assert passages["question"], "chunks_on_item keeps the input item"

    # The detector saw the answer, not the whole item — the flow names a field.
    assert ScriptedDetector.seen == [StubChatNode.answer]

    assert docs["screen"]["main"][0]["json"]["_check"]["action"] == "allow"
    assert docs["screen"]["failed"] == []
    assert docs["reply"]["main"][0]["json"]["outcome"].startswith("sent:")
    assert "review" not in docs, "the failed branch must prune when nothing failed"


async def test_a_flagged_answer_is_held_for_review(client: Client) -> None:
    """The same flow, the other verdict. `failed` is a normal port, so the
    branch is a first-class path an author wires — not an error to handle."""
    ScriptedDetector.verdict = DetectorVerdict(
        action="block", detail="an email address", confidence=0.97
    )

    output, docs, _ = await _run(client, "rag-flagged")

    assert output.status == "succeeded"  # a caught leak is an outcome, not a failure
    assert docs["screen"]["main"] == []
    flagged = docs["screen"]["failed"][0]["json"]
    assert flagged["_check"] == {
        "detector": "pii",
        "action": "block",
        "detail": "an email address",
        "confidence": 0.97,
    }
    assert docs["review"]["main"][0]["json"]["outcome"] == (
        "held for review — the pii check said block"
    )
    assert "reply" not in docs, "the main branch must prune when everything failed"


async def test_the_retrieved_ids_survive_all_the_way_to_the_screened_answer(
    client: Client,
) -> None:
    """`chunk_ids` is why `Retrieve` emits them at all: the async groundedness
    judge harvests them from a step's output document. If they stop travelling
    somewhere in the middle, a RAG pipeline silently becomes ungradeable."""
    _, docs, _ = await _run(client, "rag-ids")

    assert docs["passages"]["main"][0]["json"]["chunk_ids"] == ["c1", "c2"]
    assert docs["answer"]["main"][0]["json"]["chunk_ids"] == ["c1", "c2"]
    assert docs["screen"]["main"][0]["json"]["chunk_ids"] == ["c1", "c2"]


async def test_the_example_on_disk_is_the_flow_under_test(client: Client) -> None:
    """Guards the arrangement itself: this suite reads the shipped example
    rather than a copy, so an edit to the file that breaks the flow fails here
    instead of shipping."""
    assert json.loads(EXAMPLE.read_text())["nodes_in_order"] == [
        "start",
        "question",
        "passages",
        "answer",
        "screen",
        "reply",
        "review",
    ]

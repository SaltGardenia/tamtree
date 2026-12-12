"""Phase 3: the two seams that make the trust and knowledge layers reachable
from a pipeline (`ctx.knowledge_search` / `ctx.check`).

Both were crew-only before this: `knowledge.search` was a managed native tool
an agent had to hold, and detectors ran only inside `run_agent_step`'s inline
guard. These tests pin the node-facing halves — delegation and workspace
binding for retrieval, and for `check` the three behaviours that decide whether
a pipeline and a crew treat one detector the same way: fail-open on a crash,
fail-open on a timeout, and a loud raise for a name nobody registered.
"""

import asyncio
from typing import Any, ClassVar, Literal

import pytest
from tamtree_engine import EngineSettings, InMemoryObjectStore, RunInput, RuntimeContext
from tamtree_engine.activities.pipeline import _NodeExecutionContext
from tamtree_kernel import NodeInstance, PluginRegistry
from tamtree_kernel.guardrails import GuardrailEventRecord, GuardrailRule
from tamtree_plugin_sdk import ExecutionContext
from tamtree_plugin_sdk.extensions import DetectorVerdict, GuardrailContext
from tamtree_plugin_sdk.retrieval import RetrievalPayload, RetrievalUsed, RetrievedChunk

GROUP_GUARDRAILS = "tamtree.guardrails"

RUN = RunInput(run_id="run-k-1", flow_id="flow-k", flow_version=3, workspace_id="ws-1")
NODE = NodeInstance(id="n1", type="tamtree.noop", params={}, position=(0.0, 0.0))


class SpyRetriever:
    """Records what the context asked for, so the workspace binding is visible.

    Speaks the P2.1 `Retriever` seam (D-K10), which is the one retrieval
    protocol since knowledge-rag merged: it takes `threshold` where this
    context's published node argument is still `min_score`, and returns a
    `RetrievalPayload` that `ctx.knowledge_search` flattens back to dicts.
    """

    def __init__(self, chunks: list[RetrievedChunk] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._chunks = chunks or []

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
        self.calls.append(
            {
                "workspace_id": workspace_id,
                "kb_id": kb_id,
                "query": query,
                "k": k,
                "mode": mode,
                "threshold": threshold,
                "filters": filters,
            }
        )
        return RetrievalPayload(
            chunks=list(self._chunks),
            chunk_ids=[chunk.id for chunk in self._chunks],
            used=RetrievalUsed(
                mode=mode or "hybrid",
                k=k or len(self._chunks),
                alpha=alpha,
                distance_metric="cosine",
                embed_profile="fake",
                vector_store="fake",
                neighbor_radius=neighbor_radius or 0,
            ),
        )


class RedactDetector:
    name: ClassVar[str] = "pii"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"in", "out"})

    def __init__(self) -> None:
        self.seen: list[GuardrailContext] = []

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        self.seen.append(ctx)
        return DetectorVerdict(
            action="redact", detail="email", redacted_text="[redacted]", confidence=0.8
        )


class CleanDetector:
    name: ClassVar[str] = "clean"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"out"})

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        return DetectorVerdict(action="allow")


class CrashingDetector:
    name: ClassVar[str] = "boom"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"out"})

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        raise RuntimeError("detector exploded")


class HangingDetector:
    name: ClassVar[str] = "slow"
    passes: ClassVar[frozenset[Literal["in", "out"]]] = frozenset({"out"})

    async def check(self, text: str, ctx: GuardrailContext) -> DetectorVerdict:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


class SpyGateway:
    """The `GuardrailGateway` surface `ctx.check` touches: the judge callable
    and the append-only event writer."""

    def __init__(self, judge: Any | None = None) -> None:
        self.events: list[GuardrailEventRecord] = []
        self.judge_calls = 0
        self._judge = judge

    async def rules(
        self, workspace_id: str, *, agent_version_id: str | None = None
    ) -> list[GuardrailRule]:
        return []

    async def judge(
        self, workspace_id: str, *, run_id: str | None = None, step_id: str | None = None
    ) -> Any | None:
        self.judge_calls += 1
        return self._judge

    async def record_event(self, record: GuardrailEventRecord) -> None:
        self.events.append(record)


def _context(
    *,
    retriever: Any = None,
    detectors: dict[str, Any] | None = None,
    guardrails: Any = None,
) -> Any:
    return _NodeExecutionContext(
        run=RUN,
        node=NODE,
        inputs={},
        node_items={},
        store=InMemoryObjectStore(),
        retriever=retriever,
        detectors=detectors,
        guardrails=guardrails,
    )


def test_the_runtime_context_carries_a_retriever_and_defaults_to_none() -> None:
    """I4: a kernel with zero extensions wired must still construct. The
    retriever is the read side of the same knowledge bases `ingestor` writes."""
    bare = RuntimeContext(registry=PluginRegistry(), settings=EngineSettings())
    assert bare.retriever is None

    retriever = SpyRetriever()
    wired = RuntimeContext(
        registry=PluginRegistry(), settings=EngineSettings(), retriever=retriever
    )
    assert wired.retriever is retriever


def test_detectors_reach_the_node_context_through_the_registry_only() -> None:
    """§6.5: the engine knows no detector names. What a node may check is
    exactly what the plugin registry was given at boot."""
    registry = PluginRegistry()
    detector = RedactDetector()
    registry.register(GROUP_GUARDRAILS, detector.name, detector, plugin="test-plugin")
    assert sorted(registry.guardrails()) == ["pii"]
    assert registry.guardrails()["pii"] is detector
    assert sorted(PluginRegistry().guardrails()) == []


def test_the_node_context_still_satisfies_the_protocol() -> None:
    """CONTRACTS_VERSION 1.15.0 added two members; the in-tree implementer has
    them, which is what keeps `isinstance` true for a plugin's own doubles."""
    assert isinstance(_context(), ExecutionContext)


def test_run_mode_is_test_for_an_editor_draft_or_a_simulated_run() -> None:
    """§17.13: `flow_version` 0 is the test-run route's draft marker."""

    def mode(**changes: Any) -> str:
        run = RUN.model_copy(update=changes)
        context = _NodeExecutionContext(
            run=run, node=NODE, inputs={}, node_items={}, store=InMemoryObjectStore()
        )
        return context.run_mode()

    assert mode(flow_version=3) == "live"
    assert mode(flow_version=0) == "test"
    assert mode(flow_version=3, simulate=True) == "test"


async def test_knowledge_search_delegates_bound_to_this_runs_workspace() -> None:
    """A node names a KB; it never names a tenant. The workspace comes from the
    run, so a node cannot search another workspace's knowledge base even by
    passing a `kb_id` it somehow learned."""
    retriever = SpyRetriever(
        [
            RetrievedChunk(
                id="c1",
                document_id="doc-1",
                document_title="alpha.txt",
                ord=0,
                text="alpha",
                score=0.9,
                metadata={"lang": "en"},
            )
        ]
    )
    ctx = _context(retriever=retriever)

    hits = await ctx.knowledge_search(
        "kb-7", "what is alpha?", k=3, mode="dense", min_score=0.5, filters={"lang": "en"}
    )

    assert hits == [
        {
            "id": "c1",
            "text": "alpha",
            "score": 0.9,
            "document_id": "doc-1",
            "ord": 0,
            "metadata": {"lang": "en"},
            "document_title": "alpha.txt",  # 5.7: what an answer cites
        }
    ]
    assert retriever.calls == [
        {
            "workspace_id": "ws-1",  # from the run, never from the node
            "kb_id": "kb-7",
            "query": "what is alpha?",
            "k": 3,
            "mode": "dense",
            # The node argument is `min_score`; the seam spells it `threshold`.
            "threshold": 0.5,
            "filters": {"lang": "en"},
        }
    ]


async def test_knowledge_search_without_a_retriever_says_so() -> None:
    """I4: the kernel boots with zero extensions wired, so this path exists on
    every worker. It must read as a configuration problem, not a missing KB."""
    ctx = _context()
    with pytest.raises(RuntimeError, match="no knowledge backend configured"):
        await ctx.knowledge_search("kb-7", "q")


async def test_check_runs_one_named_detector_and_returns_the_full_verdict() -> None:
    """Always the whole dict, so a node reads `redacted_text` without probing
    for keys — and the detector sees this run's coordinates, which is what lets
    a judge-tier detector attribute what it scored."""
    detector = RedactDetector()
    ctx = _context(detectors={"pii": detector})

    verdict = await ctx.check("pii", "mail me at a@b.com")

    assert verdict == {
        "action": "redact",
        "detail": "email",
        "redacted_text": "[redacted]",
        "confidence": 0.8,
        "detector_error": False,
    }
    seen = detector.seen[0]
    assert (seen.workspace_id, seen.run_id, seen.step_id) == ("ws-1", "run-k-1", "n1")
    assert seen.direction == "out"  # the default a node gets


async def test_check_passes_direction_and_config_through() -> None:
    detector = RedactDetector()
    ctx = _context(detectors={"pii": detector})

    await ctx.check("pii", "hi", direction="in", config={"threshold": 0.4})

    assert detector.seen[0].direction == "in"
    assert detector.seen[0].config == {"threshold": 0.4}


async def test_an_unregistered_detector_raises_and_names_what_is_installed() -> None:
    """An authoring mistake, not a runtime condition. Failing open here would
    ship a flow whose safety check never ran and never said so — and the raise
    is a `NodeConfigurationError`, so the step fails **non-retryably** rather
    than burning its retry budget on a name that cannot appear."""
    from tamtree_plugin_sdk import NodeConfigurationError

    ctx = _context(detectors={"pii": RedactDetector(), "clean": CleanDetector()})
    with pytest.raises(NodeConfigurationError, match="unknown guardrail detector 'nope'"):
        await ctx.check("nope", "hi")
    with pytest.raises(NodeConfigurationError, match="clean, pii"):
        await ctx.check("nope", "hi")


async def test_a_worker_with_no_detectors_installed_says_none() -> None:
    from tamtree_plugin_sdk import NodeConfigurationError

    ctx = _context()
    with pytest.raises(NodeConfigurationError, match="has none installed"):
        await ctx.check("pii", "hi")


async def test_a_crashing_detector_fails_open() -> None:
    """The inline tier's documented policy. Diverging would mean one detector
    failure blocks a pipeline but not a crew — the same flow, two verdicts."""
    ctx = _context(detectors={"boom": CrashingDetector()})

    verdict = await ctx.check("boom", "hi")

    assert verdict["action"] == "allow"
    assert verdict["detector_error"] is True
    assert verdict["confidence"] == 0.0
    assert "RuntimeError" in (verdict["detail"] or "")
    assert "detector exploded" in (verdict["detail"] or "")


async def test_a_hanging_detector_times_out_and_fails_open() -> None:
    """Under the same per-detector budget the inline runner applies — a
    detector that wedges must not wedge the step with it."""
    ctx = _context(detectors={"slow": HangingDetector()})

    with_short_budget = "tamtree_engine.activities.pipeline.DEFAULT_DETECTOR_TIMEOUT_S"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(with_short_budget, 0.01)
        verdict = await ctx.check("slow", "hi")

    assert verdict["action"] == "allow"
    assert verdict["detector_error"] is True
    assert "TimeoutError" in (verdict["detail"] or "")


async def test_a_verdict_lands_in_the_guardrail_event_log() -> None:
    """A node's verdict is a workspace guardrail observation like any other:
    same writer, same record shape, attributed to the run's own flow (OB2-T7)."""
    gateway = SpyGateway()
    ctx = _context(detectors={"pii": RedactDetector()}, guardrails=gateway)

    await ctx.check("pii", "mail me at a@b.com")

    assert len(gateway.events) == 1
    event = gateway.events[0]
    assert (event.workspace_id, event.run_id, event.step_id) == ("ws-1", "run-k-1", "n1")
    assert (event.flow_id, event.flow_version) == ("flow-k", 3)
    assert (event.detector, event.action, event.tier) == ("pii", "redact", "inline")
    assert event.detector_error is False


async def test_clean_allows_are_not_recorded_but_detector_errors_are() -> None:
    """`StepGuard` skips clean allows and so does this: a Check node runs once
    per *item*, so recording every pass would write a row per item of every
    batch and bury the decisions someone needs to find. An error is not clean."""
    gateway = SpyGateway()
    ctx = _context(
        detectors={"clean": CleanDetector(), "boom": CrashingDetector()}, guardrails=gateway
    )

    await ctx.check("clean", "hi")
    assert gateway.events == []

    await ctx.check("boom", "hi")
    assert [(e.detector, e.detector_error) for e in gateway.events] == [("boom", True)]


async def test_checks_run_without_a_gateway_wired() -> None:
    """I4 again: no gateway ⇒ no event log, but the detector still runs. The
    check is the node's own policy; persistence is the workspace's."""
    ctx = _context(detectors={"pii": RedactDetector()})
    assert (await ctx.check("pii", "hi"))["action"] == "redact"


async def test_the_judge_is_resolved_once_per_step() -> None:
    """Judge-tier detectors need the workspace's judge callable, and a Check
    node runs per item — resolving it per call would be a gateway round trip
    per item."""

    async def judge(system: str, user: str) -> str:
        return "ok"

    gateway = SpyGateway(judge=judge)
    detector = RedactDetector()
    ctx = _context(detectors={"pii": detector}, guardrails=gateway)

    await ctx.check("pii", "one")
    await ctx.check("pii", "two")
    await ctx.check("pii", "three")

    assert gateway.judge_calls == 1
    assert all(seen.judge is judge for seen in detector.seen)


async def test_no_gateway_means_no_judge_rather_than_a_crash() -> None:
    """A judge detector with no judge wired fails open by its own contract —
    it must find None there, not an exception."""
    detector = RedactDetector()
    ctx = _context(detectors={"pii": detector})
    await ctx.check("pii", "hi")
    assert detector.seen[0].judge is None
